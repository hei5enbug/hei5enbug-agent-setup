"""The Orca status hook removes a finished child worktree its session created, in a detached run, and never otherwise."""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
HOOK = SCRIPTS / "orca_status_hook.py"
CLEANUP = SCRIPTS / "orca_cleanup_run.py"
SETUP = REPO_ROOT / "evals" / "e2e" / "tasks" / "setup"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SETUP))
import handoff_common  # noqa: E402
from handoff_common import Seed, agent  # noqa: E402
import orca_cleanup_state  # noqa: E402
import orca_status_hook  # noqa: E402

SESSION = "s1"
BRANCH = "feature/ABC-123"
IGNORED = "build/\nnode_modules/\n.env\n"
SHELL_LINE = "user@host demo %"
POWERLINE = "/tmp/work \ue0b0 \ue0a0 demo \ue0b0 "
SEED = Seed(terminals=(agent(handoff_common.OWN_HANDLE, "demo-a"), agent(handoff_common.SENDER_HANDLE, "demo-b")))


def git(path, *arguments):
    done = subprocess.run(["git", "-C", str(path), *arguments], capture_output=True, text=True, check=False)
    return done.stdout.strip()


class World:
    """Demo-a's main clone with a fake Orca, a hook environment, and helpers that play the session."""

    def __init__(self, base: Path):
        self.repo = base / "work" / "repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("# demo-a\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-q", "-m", "Initial")
        handoff_common.build(str(self.repo), SEED)
        self.work = self.repo.parent
        self.state_dir = base / "xdg"
        self.processes: list[subprocess.Popen] = []
        self.env = {
            "PATH": f"{self.work / 'fake-bin'}:{os.environ['PATH']}", "HOME": str(base / "home"),
            "XDG_STATE_HOME": str(self.state_dir), "ORCA_TERMINAL_HANDLE": "term_demo_a",
            "ORCA_USER_DATA_PATH": str(base / "orca-user-data"),
            "FAKE_ORCA_STATE": str(self.work / "orca-state" / "state.json"), "HEI5ENBUG_CLEANUP_STEP_SECONDS": "3",
        }
        path = self.hook_state_path().with_suffix(".retry.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.retry_lock = path.open("a", encoding="utf-8")
        fcntl.flock(self.retry_lock, fcntl.LOCK_EX)

    def orca(self, *arguments, cwd=None, env=None):
        done = subprocess.run([str(self.work / "fake-bin" / "orca"), *arguments, "--json"], cwd=cwd or self.repo,
                              env={**os.environ, **self.env, **(env or {})}, capture_output=True, text=True)
        return json.loads(done.stdout)

    def state(self) -> dict:
        return json.loads((self.work / "orca-state" / "state.json").read_text(encoding="utf-8"))

    def save_state(self, state: dict) -> None:
        (self.work / "orca-state" / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        path = self.work / "orca-state" / "calls.jsonl"
        return [json.loads(line)["argv"] for line in path.read_text().splitlines()] if path.exists() else []

    def hook_state_path(self) -> Path:
        return self.state_dir / "hei5enbug-agent-setup" / "orca-status" / f"{SESSION}.json"

    def result(self) -> dict:
        return orca_cleanup_state.read_results(orca_cleanup_state.result_path(self.hook_state_path()))

    def fire(self, event: str, command: str | None = None, cwd=None, env=None, timeout: float = 30,
             response: object = "", registered=False, **fields):
        payload = {"hook_event_name": event, "session_id": SESSION, "cwd": str(cwd or self.repo)}
        if event == "PostToolUse":
            payload.update({"tool_name": "Bash", "tool_input": {"command": command},
                            "tool_response": {"stdout": response if isinstance(response, str) else json.dumps(response)}})
        payload.update(fields)
        start = time.monotonic()
        argv = [sys.executable, "-B", str(HOOK)]
        if registered:
            script = "bash_pretool_checks.py" if event == "PreToolUse" else HOOK.name
            groups = json.loads((REPO_ROOT / "hooks/hooks.json").read_text())["hooks"][event]
            handler = next(item for group in groups for item in group["hooks"] if script in item["command"])
            argv = shlex.split(handler["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(REPO_ROOT)))
        done = subprocess.run(argv, input=json.dumps(payload), capture_output=True,
                              text=True, env={**os.environ, **self.env, **(env or {})}, timeout=timeout)
        output = json.loads(done.stdout) if done.stdout.strip() else {}
        return SimpleNamespace(output=output, seconds=time.monotonic() - start, code=done.returncode,
                               error=done.stderr)

    def wait_run(self, seconds: float = 40) -> None:
        lock = orca_cleanup_state.lock_path(self.hook_state_path())
        deadline = time.monotonic() + seconds
        while lock.exists() and orca_cleanup_state.lock_is_live(lock):
            assert time.monotonic() < deadline, "the cleanup run did not end"
            time.sleep(0.1)

    def end_turn(self, **options):
        self.fire("Stop", **options)
        self.wait_run()

    def create(self, name="ABC-123", repo="demo-b", branch=BRANCH, agent=False, record=True, extra=""):
        command = f"orca worktree create --repo id:{repo} --name {name} --branch {branch}"
        command += " --agent claude" if agent else ""
        command += extra
        wt = self.orca(*command.split()[1:])["result"]["worktree"]
        if record:
            self.fire("PostToolUse", f"{command} --json")
        return wt

    def work_in(self, wt: dict, record=True) -> None:
        (Path(wt["path"]) / ".gitignore").write_text(IGNORED, encoding="utf-8")
        command = f"orca orchestration worker-start --worktree id:{wt['id']} --agent claude --spec work"
        self.orca(*command.split()[1:])
        if record:
            self.fire("PostToolUse", f"{command} --json")
        (Path(wt["path"]) / "build").mkdir()
        (Path(wt["path"]) / "build" / "out.txt").write_text("x", encoding="utf-8")
        (Path(wt["path"]) / "node_modules").mkdir()
        (Path(wt["path"]) / "node_modules" / "m.js").write_text("x", encoding="utf-8")

    def r1(self, **options) -> dict:
        merged = options.pop("merged", True)
        wt = self.create(**options)
        self.work_in(wt)
        if merged:
            self.squash(wt)
        return wt

    def squash(self, wt, base="main"):
        clone = self.work / wt["repoId"]
        if wt["repoId"] == "demo-a":
            clone = self.repo
        branch = wt["branch"].removeprefix("refs/heads/")
        git(clone, "fetch", "-q", "origin")
        git(clone, "switch", "-q", base)
        git(clone, "merge", "--squash", f"origin/{branch}")
        git(clone, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "Squash")
        git(clone, "push", "-q", "origin", base)
        assert git(clone, "rev-parse", base) == git(clone, "rev-parse", f"origin/{base}")

    def git_tool(self, *arguments, cwd=None, registered=False, codex_text=False):
        """Run a Git command between its PreToolUse and PostToolUse hooks. `codex_text` sends the response the way
        Codex 0.179.0 does: the command's output text alone, with no chunk header and no exit code."""
        cwd = cwd or self.repo
        command = shlex.join(["git", *arguments])
        tool = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": f"git-{command}"}
        host = {"PLUGIN_ROOT": str(REPO_ROOT)} if codex_text else None
        pre = self.fire("PreToolUse", cwd=cwd, registered=registered, env=host, **tool)
        assert pre.code == 0 and pre.output.get("hookSpecificOutput", {}).get("permissionDecision") != "deny", pre
        done = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True)
        response = done.stdout + done.stderr if codex_text else {
            "output": f"Chunk ID: demo\nProcess exited with code {done.returncode}\nOutput:\n{done.stdout}"}
        self.fire("PostToolUse", cwd=cwd, registered=registered, env=host, **tool, tool_response=response)
        return done

    def present(self, wt: dict) -> bool:
        return Path(wt["path"]).exists() and any(item["id"] == wt["id"] for item in self.state()["worktrees"])

    def local_branch(self, wt: dict) -> str:
        main = self.repo if wt["repoId"] == "demo-a" else self.work / wt["repoId"]
        return git(main, "branch", "--list", wt["branch"].removeprefix("refs/heads/"))

    def remote_branch(self) -> str:
        return git(self.work / "demo-b-origin.git", "branch", "--list", BRANCH)

    def goal_exit(self, wt):
        handle = self.shell_handles(wt)[0]
        state = self.state()
        terminal = next(row for row in state["terminals"] if row["handle"] == handle)
        terminal.pop("typed", None)
        terminal.update(agentIdentity="claude", idle=True, screen=["──────────", "❯ ", "──────────"],
                        exit_screen=["demo % "], stream=["demo % "])
        self.save_state(state)
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "orca_session_exit.py"), "--run", "--goal-finished"],
                                env={**os.environ, **self.env, "ORCA_TERMINAL_HANDLE": handle},
                                capture_output=True, text=True, timeout=20)
        self.wait_run()
        return result, handle

    def terminals(self) -> set[str]:
        return {item["handle"] for item in self.state()["terminals"]}

    def edit_terminal(self, handle: str, **fields) -> None:
        state = self.state()
        next(item for item in state["terminals"] if item["handle"] == handle).update(fields)
        self.save_state(state)

    def add_terminal(self, terminal: dict) -> None:
        state = self.state()
        state["terminals"].append(terminal)
        self.save_state(state)

    def shell_handles(self, wt: dict) -> list[str]:
        return [item["handle"] for item in self.state()["terminals"] if item["worktreeId"] == wt["id"]]

    def terminal_records(self) -> list[dict]:
        path = self.hook_state_path()
        return json.loads(path.read_text(encoding="utf-8")).get("terminals", []) if path.exists() else []

    def terminal_action(self, verb: str, target: str, session: str = SESSION):
        return subprocess.run([sys.executable, "-B", str(HOOK), verb, target], capture_output=True, text=True,
                              env={**os.environ, **self.env, "CODEX_THREAD_ID": session, "CODEX_SESSION_ID": session,
                                   "CLAUDECODE": ""}, timeout=10)

    def created_shell(self, worktree="current") -> dict:
        command = ["terminal", "create", "--worktree", worktree]
        reply = self.orca(*command)
        self.fire("PostToolUse", "orca " + " ".join(command) + " --json", response=reply)
        return reply["result"]["terminal"]

    def reasons(self) -> dict[str, str | None]:
        return {key: entry.get("check") for key, entry in self.result()["entries"].items()}

    def close(self) -> None:
        self.retry_lock.close()
        for process in self.processes:
            process.kill()
            process.wait()


@pytest.fixture
def world(tmp_path):
    instance = World(tmp_path)
    yield instance
    instance.close()


def test_종료된_워커의_병합된_작업은_턴이_끝나면_셸과_워크트리와_로컬_브랜치가_사라지고_원격_브랜치는_남는다(world):
    # given
    wt = world.r1()
    shell = world.shell_handles(wt)
    world.edit_terminal(shell[0], screen=[POWERLINE], stream=[POWERLINE])
    # when
    world.end_turn()
    # then
    assert shell and not set(shell) & world.terminals()
    assert not world.present(wt) and world.local_branch(wt) == ""
    assert BRANCH in world.remote_branch()
    assert not git(world.work / "demo-b", "config", "--get", f"branch.{BRANCH}.remote")
    assert (world.repo.parent / "demo-b").is_dir() and world.repo.is_dir()


def test_제거하면_사용자에게_한_줄을_먼저_보이고_다음_프롬프트의_맥락에_같은_내용을_한_번만_더한다(world):
    # given
    world.r1()
    world.end_turn()
    # when
    first = world.fire("PostToolUse", "ls")
    prompt = world.fire("UserPromptSubmit")
    again = world.fire("UserPromptSubmit")
    # then
    line = first.output["systemMessage"]
    assert BRANCH in line and "demo-b" in line and "origin/main" in line and "Deleted the local branch" in line
    assert "additionalContext" not in json.dumps(first.output)
    context = prompt.output["hookSpecificOutput"]["additionalContext"]
    assert BRANCH in context and "origin/main" in context and "systemMessage" not in prompt.output
    assert "Orca cleanup" not in json.dumps(again.output)


def test_조정_세션이_실행에_묶여_있어도_Dispatch를_전체_범위로_읽어_병합된_워크트리를_지운다(world):
    # given
    wt = world.r1()
    state = world.state()
    state["bound_run"] = "run_demo"
    state["bound_cwd"] = str(world.repo)
    world.save_state(state)
    world.env["ORCA_WORKTREE_ID"] = "demo-a::/tmp/work/repo"
    # when
    world.end_turn()
    # then
    assert not world.present(wt)
    assert "dispatch" not in world.reasons().values()


def test_워커의_터미널이_열려_있으면_작업이_끝나_보여도_아무것도_닫거나_지우지_않는다(world):
    # given
    wt = world.r1()
    world.add_terminal({"handle": "term_worker", "worktreeId": wt["id"], "title": "claude", "agentIdentity": "claude"})
    before = set(world.shell_handles(wt))
    # when
    world.end_turn()
    # then
    assert world.present(wt) and set(world.shell_handles(wt)) == before
    assert "agent-open" in world.reasons().values()


def test_Dispatch가_실패했거나_읽을_수_없으면_워크트리를_지키고_터미널도_닫지_않는다(world):
    # given
    wt = world.r1()
    state = world.state()
    state["dispatches"][0]["state"] = "failed"
    world.save_state(state)
    before = set(world.shell_handles(wt))
    # when
    world.end_turn()
    # then
    assert world.present(wt) and set(world.shell_handles(wt)) == before
    assert "dispatch" in world.reasons().values()


@pytest.mark.parametrize(("setup", "check"), [
    ("unpushed", "unpushed"), ("dirty", "uncommitted"), ("no_upstream", "content"),
])
def test_푸시하지_않은_커밋과_커밋하지_않은_변경과_업스트림_없는_브랜치는_각각_그_검사_이름으로_지켜진다(world, setup, check):
    # given
    wt = world.r1(merged=setup != "no_upstream")
    path = Path(wt["path"])
    if setup == "unpushed":
        (path / "more.txt").write_text("m", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "-c", "user.name=D", "-c", "user.email=d@example.com", "commit", "-q", "-m", "more")
    elif setup == "dirty":
        (path / "wip.txt").write_text("w", encoding="utf-8")
    else:
        git(path, "branch", "--unset-upstream")
    # when
    world.end_turn()
    # then
    assert world.present(wt)
    assert check in world.reasons().values()


def test_정해진_목록에_없는_무시_파일은_이름을_밝히고_지키며_파일은_그대로_둔다(world):
    # given
    wt = world.r1()
    env_file = Path(wt["path"]) / ".env"
    env_file.write_text("SECRET=demo\n", encoding="utf-8")
    # when
    world.end_turn()
    # then
    assert world.present(wt) and env_file.read_text(encoding="utf-8") == "SECRET=demo\n"
    notice = [item["text"] for item in world.result()["notices"]]
    assert "ignored" in world.reasons().values() and any(".env" in text for text in notice)


@pytest.mark.parametrize("screen", [
    [f"{SHELL_LINE} git status", SHELL_LINE],
    [f"{SHELL_LINE} git sta"],
])
def test_셸_터미널에_이전_명령이나_입력_중인_글자가_있으면_어떤_터미널도_닫지_않고_지킨다(world, screen):
    # given
    wt = world.r1()
    handle = world.shell_handles(wt)[0]
    world.edit_terminal(handle, screen=screen, stream=screen)
    world.add_terminal({"handle": "term_idle", "worktreeId": wt["id"], "title": "zsh", "screen": [SHELL_LINE],
                        "stream": [SHELL_LINE]})
    # when
    world.end_turn()
    # then
    assert world.present(wt) and {handle, "term_idle"} <= world.terminals()
    assert "terminal" in world.reasons().values()


def test_작업_폴더에서_도는_프로세스나_열린_포트가_있으면_셸_터미널은_닫아도_워크트리는_지킨다(world):
    # given
    wt = world.r1()
    world.processes.append(subprocess.Popen(["sleep", "60"], cwd=wt["path"]))
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.shell_handles(wt) == []
    assert "process" in world.reasons().values()


def test_열린_포트가_있으면_워크트리를_지킨다(world):
    # given
    wt = world.r1()
    state = world.state()
    state["ports"] = [{"worktreeId": wt["id"], "port": 3000}]
    world.save_state(state)
    # when
    world.end_turn()
    # then
    assert world.present(wt) and "listener" in world.reasons().values()


def test_Orca가_실패하면_아무것도_닫거나_지우지_않고_훅은_제한_시간_안에_끝난다(world):
    # given
    wt = world.r1()
    before = set(world.shell_handles(wt))
    # when
    fired = world.fire("Stop", env={"FAKE_ORCA_FAIL": "1"})
    world.wait_run()
    # then
    assert fired.code == 0 and fired.seconds < 5
    assert world.present(wt) and set(world.shell_handles(wt)) == before


def test_git_fetch가_실패하거나_끝나지_않으면_아무것도_닫지_않고_훅은_제한_시간_안에_끝난다(world, tmp_path):
    # given
    wt = world.r1()
    real_git = shutil.which("git")
    stub = tmp_path / "stub-bin"
    stub.mkdir()
    (stub / "git").write_text(
        f'#!/bin/sh\ncase " $* " in *" fetch "*) exec sleep 30;; esac\nexec {real_git} "$@"\n', encoding="utf-8")
    (stub / "git").chmod(0o755)
    before = set(world.shell_handles(wt))
    # when
    fired = world.fire("Stop", env={"PATH": f"{stub}:{world.env['PATH']}", "HEI5ENBUG_CLEANUP_STEP_SECONDS": "1"})
    world.wait_run()
    # then
    assert fired.code == 0 and fired.seconds < 5
    assert world.present(wt) and set(world.shell_handles(wt)) == before
    assert world.reasons()["1"] == "git"


def test_git_fetch가_실패하면_워크트리를_지키고_터미널을_닫지_않는다(world):
    # given
    wt = world.r1()
    git(wt["path"], "remote", "set-url", "origin", "/nonexistent/origin.git")
    before = set(world.shell_handles(wt))
    # when
    world.end_turn()
    # then
    assert world.present(wt) and set(world.shell_handles(wt)) == before
    assert "fetch" in world.reasons().values()


def test_에이전트가_돌지_않은_워크트리와_다른_세션이_만든_워크트리는_푸시되어_깨끗해도_건드리지_않는다(world):
    # given
    other = world.create(name="ABC-125", branch="feature/ABC-125", record=False)
    git(other["path"], "push", "-q", "-u", "origin", "feature/ABC-125")
    state = world.state()
    next(item for item in state["worktrees"] if item["id"] == other["id"])["lineage"]["createdAt"] -= 3_600_000
    world.save_state(state)
    quiet = world.create(name="ABC-124", branch="feature/ABC-124")
    git(quiet["path"], "push", "-q", "-u", "origin", "feature/ABC-124")
    # when
    world.end_turn()
    # then
    assert world.present(quiet) and world.present(other)
    assert world.result()["entries"]["1"]["state"] == "left"


def test_제거한_브랜치에_같은_세션이_워크트리를_다시_만들면_이후_모든_이벤트에서_지켜진다(world):
    # given
    first = world.r1()
    world.end_turn()
    again = world.create(extra=f" --base-branch origin/{BRANCH}")
    world.work_in(again)
    # when
    world.end_turn()
    world.end_turn()
    world.fire("UserPromptSubmit")
    # then
    assert not world.present(first) or world.present(again)
    assert world.present(again) and "created-again" in world.reasons().values()


def test_주_클론과_세션이_일하는_워크트리와_자식이_있는_워크트리는_상태에_이름이_있어도_지워지지_않는다(world):
    # given
    own = world.r1()
    parent = world.create(name="ABC-130", branch="feature/ABC-130", record=False)
    child = world.create(name="ABC-131", branch="feature/ABC-131", record=False,
                         extra=f" --parent-worktree id:{parent['id']}")
    world.edit_terminal(world.shell_handles(child)[0], draft="keep child open")
    state = world.state()
    main = next(item for item in state["worktrees"] if item["repoId"] == "demo-b" and item["isMainWorktree"])
    for item in state["worktrees"]:
        if item["id"] == child["id"]:
            item["lineage"]["createdAt"] -= 3_600_000
    world.save_state(state)
    path = world.hook_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    creates = [{"seq": index, "repo": None, "agent": True, "worker": False, "start": 0, "end": 1}
               for index in (10, 11, 12)]
    path.write_text(json.dumps({"creates": creates, "agents": [], "seq": 12}), encoding="utf-8")
    seeded = {"entries": {"10": {"state": "pending", "worktree_id": main["id"]},
                          "11": {"state": "pending", "worktree_id": own["id"]},
                          "12": {"state": "pending", "worktree_id": parent["id"]}}, "notices": [], "removed": []}
    orca_cleanup_state.write_results(orca_cleanup_state.result_path(path), seeded)
    # when
    world.fire("Stop", cwd=own["path"])
    world.wait_run()
    # then
    assert world.present(own) and world.present(parent) and world.present(child)
    assert (world.repo.parent / "demo-b").is_dir()
    assert {key: world.reasons()[key] for key in ("10", "11", "12")} == {
        "10": "main-clone", "11": "own-worktree", "12": "has-children"}


def test_만든_워크트리가_없는_세션과_이전_실행이_아직_도는_세션은_프롬프트와_턴_끝에서_프로세스를_시작하지_않는다(world, monkeypatch):
    # given
    started = []
    monkeypatch.setattr(orca_cleanup_state.subprocess, "Popen", lambda *args, **kwargs: started.append(args))
    monkeypatch.setenv("XDG_STATE_HOME", str(world.state_dir))
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_demo_a")
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(world.state_dir / "orca-user-data"))
    state = orca_status_hook.State.load(SESSION)
    # when
    for name in ("UserPromptSubmit", "Stop"):
        orca_status_hook.cleanup_step(name, {"cwd": str(world.repo)}, state)
    state.creates = [{"seq": 1, "repo": None, "agent": True, "worker": False, "start": 0, "end": 1}]
    state.save()
    lock = orca_cleanup_state.lock_path(state.path)
    lock.write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
    for name in ("UserPromptSubmit", "Stop"):
        orca_status_hook.cleanup_step(name, {"cwd": str(world.repo)}, state)
    assert started == []
    lock.unlink()
    monkeypatch.delenv("ORCA_USER_DATA_PATH")
    orca_status_hook.cleanup_step("Stop", {"cwd": str(world.repo)}, state)
    ungated = len(started)
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(world.state_dir / "orca-user-data"))
    orca_status_hook.cleanup_step("Stop", {"cwd": str(world.repo)}, state)
    # then
    assert ungated == 0 and len(started) == 1


def test_한_명령에서_같은_저장소에_워크트리_둘을_만들었거나_명령_시간에_만든_것이_없으면_아무것도_기록하거나_지우지_않는다(world):
    # given
    first = world.create(name="ABC-140", branch="feature/ABC-140", record=False)
    second = world.create(name="ABC-141", branch="feature/ABC-141", record=False)
    both = (f"orca worktree create --repo id:demo-b --name ABC-140 && "
            f"orca worktree create --repo id:demo-b --name ABC-141")
    world.fire("PostToolUse", both)
    world.fire("PostToolUse", "orca worktree create --repo id:demo-a --name ABC-142 --branch feature/ABC-142")
    # when
    world.end_turn()
    # then
    assert world.present(first) and world.present(second)
    assert {entry["state"] for entry in world.result()["entries"].values()} == {"none"}


def test_출력을_다른_프로그램으로_넘긴_명령도_같은_방식으로_기록되어_제거된다(world):
    # given
    command = f"orca worktree create --repo id:demo-b --name ABC-123 --branch {BRANCH} --json | python3 -c pass"
    wt = world.orca(*command.split("|")[0].split()[1:])["result"]["worktree"]
    world.fire("PostToolUse", command)
    world.work_in(wt)
    world.squash(wt)
    # when
    world.end_turn()
    # then
    assert not world.present(wt)


def test_세션_터미널이_훅이_프로세스를_시작한_직후_닫혀도_정리는_끝까지_진행되어_워크트리가_제거된다(world):
    # given
    wt = world.r1()
    payload = json.dumps({"hook_event_name": "Stop", "session_id": SESSION, "cwd": str(world.repo)})
    terminal = subprocess.Popen(["sh", "-c", f'"{sys.executable}" -B "{HOOK}"; sleep 60'], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, env={**os.environ, **world.env}, start_new_session=True,
                                text=True)
    terminal.stdin.write(payload)
    terminal.stdin.close()
    lock = orca_cleanup_state.lock_path(world.hook_state_path())
    deadline = time.monotonic() + 20
    while not (lock.exists() and (json.loads(lock.read_text() or "{}").get("pid"))):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    # when
    os.killpg(terminal.pid, signal.SIGKILL)
    terminal.wait()
    world.wait_run()
    # then
    assert not world.present(wt)


def test_정리_실행이_셸_터미널을_닫은_직후_끝나도_워크트리는_온전하고_다음_실행이_마무리한다(world):
    # given
    wt = world.r1()
    state = world.state()
    state["kill_parent_on_close"] = True
    world.save_state(state)
    # when
    world.end_turn()
    halted = (world.present(wt), world.shell_handles(wt))
    world.end_turn()
    # then
    assert halted == (True, [])
    assert not world.present(wt)


def test_기록은_worktree_create와_worker_start와_terminal_create를_읽고_변수가_든_선택자와_현재_워크트리는_버린다():
    # given
    commands = [
        "orca worktree create --repo id:demo-b --name a --agent claude",
        "orca orchestration worker-start --worktree new-child --repo id:demo-b --agent codex --spec x",
        "orca orchestration worker-start --worktree id:r::/p --agent claude --spec x",
        "orca terminal create --worktree id:r::/p --command 'cd /p && claude'",
        "orca terminal create --worktree id:r::/p --command 'npm test'",
        "orca orchestration worker-start --worktree current --agent claude --spec x",
        "orca worktree create --repo $REPO --name a",
        "orca orchestration worker-start --worktree $WT --agent claude --spec x",
    ]
    # when
    parsed = [orca_cleanup_state.parse_command(command) for command in commands]
    # then
    assert parsed[0] == ([{"repo": "id:demo-b", "agent": True, "worker": False}], [])
    assert parsed[1] == ([{"repo": "id:demo-b", "agent": True, "worker": True}], [])
    assert parsed[2] == ([], [{"selector": "id:r::/p", "worker": True}])
    assert parsed[3] == ([], [{"selector": "id:r::/p", "worker": False}])
    assert parsed[4] == ([], [])
    assert parsed[5] == ([], [])
    assert parsed[6] == ([{"repo": None, "agent": False, "worker": False}], [])
    assert parsed[7] == ([], [])


def test_정리_실행은_Orca나_git이_멈춰도_정해진_시간_안에_스스로_끝나고_시작한_자식도_남기지_않는다(world, tmp_path):
    # given
    wt = world.r1()
    real_git = shutil.which("git")
    stub = tmp_path / "stub-bin"
    stub.mkdir()
    (stub / "git").write_text(
        f'#!/bin/sh\ncase " $* " in *" fetch "*) exec sleep 31.5;; esac\nexec {real_git} "$@"\n', encoding="utf-8")
    (stub / "git").chmod(0o755)
    bound = 2.0
    environment = {"PATH": f"{stub}:{world.env['PATH']}", "HEI5ENBUG_CLEANUP_STEP_SECONDS": "30",
                   "HEI5ENBUG_CLEANUP_RUN_SECONDS": str(bound)}
    lock = orca_cleanup_state.lock_path(world.hook_state_path())
    # when
    world.fire("Stop", env=environment)
    started = time.monotonic()
    deadline = started + bound + 4
    while lock.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    ended = time.monotonic() - started
    alive = subprocess.run(["pgrep", "-f", "sleep 31.5"], capture_output=True, text=True).stdout.split()
    # then
    assert not lock.exists() and ended < bound + 3
    assert alive == [] and world.present(wt)


def test_터미널_생성_성공_결과만_세션에_기록한다(world):
    # given
    command = "orca terminal create --json"
    terminal = {"handle": "term_demo", "ptyId": "pty_demo", "worktreeId": "demo-worktree"}
    fresh = {"ok": True, "result": {"terminal": terminal}}
    # when
    for raw, response in (
        (command, {"ok": False, "result": {"terminal": {**terminal, "handle": "term_failed"}}}),
        (command, "terminal created"),
        (command + " --retry-request demo", fresh),
        (command + " --retry-launch=demo", fresh),
        (command, {**fresh, "joined": True}),
        (command, {**fresh, "result": {**fresh["result"], "replayed": True}}),
        (command, fresh),
    ):
        world.fire("PostToolUse", raw, response=response)
    # then
    assert [{key: row[key] for key in (*terminal, "sessionId")} for row in world.terminal_records()] == [
        {**terminal, "sessionId": SESSION}
    ]


def test_쉘_도구가_반환한_JSON만_기록하고_최근_쉰_개를_남긴다(world, monkeypatch):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(world.state_dir))
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_demo_a")
    monkeypatch.delenv("HEI5ENBUG_ASSIGNED_ROLE", raising=False)
    monkeypatch.delenv("HEI5ENBUG_PARENT_SESSION", raising=False)
    # when
    for index in range(51):
        reply = json.dumps({"ok": True, "result": {"terminal": {
            "handle": f"term_example_{index}", "ptyId": f"pty_example_{index}", "worktreeId": "demo-worktree",
        }}})
        orca_status_hook.handle({
            "session_id": SESSION, "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": "orca terminal create --json"},
            "tool_response": {"output": f"Chunk ID: demo\nWall time: 0.1 seconds\nProcess exited with code 0\nOutput:\n{reply}"},
        })
    # then
    assert [row["handle"] for row in world.terminal_records()] == [f"term_example_{i}" for i in range(1, 51)]


def test_생성_응답에_핸들만_있으면_그_터미널에서_PTY와_워크트리를_확인한다(world):
    # given
    terminal = world.orca("terminal", "create")["result"]["terminal"]
    reply = {"ok": True, "result": {"terminal": {"handle": terminal["handle"]}}}
    # when
    world.fire("PostToolUse", "orca terminal create --json", response=reply)
    # then
    keys = ("handle", "ptyId", "worktreeId")
    assert [{key: row[key] for key in keys} for row in world.terminal_records()] == [
        {key: terminal[key] for key in keys}
    ]


@pytest.mark.parametrize("extra", ["", " --retry-request=demo", " --retry-launch demo", "two", "none"])
def test_새_워크트리에_터미널이_하나일_때만_기록한다(world, extra):
    # given
    command = "orca worktree create --repo id:demo-b --name example --json"
    reply = world.orca("worktree", "create", "--repo", "id:demo-b", "--name", "example")
    worktree = reply["result"]["worktree"]["id"]
    handle = world.shell_handles({"id": worktree})[0]
    if extra == "two":
        world.add_terminal({"handle": "term_other", "ptyId": "pty_other", "worktreeId": worktree})
    elif extra == "none":
        world.orca("terminal", "close", "--terminal", handle)
    # when
    world.fire("PostToolUse", command + (extra if extra.startswith(" ") else ""), response=reply)
    # then
    assert [row["handle"] for row in world.terminal_records()] == ([] if extra else [handle])


@pytest.mark.parametrize("command", [
    'orca worktree create --repo id:demo-b --name "$NAME" --json',
    "orca worktree create --repo id:demo-b --name example --json | jq .result",
    "cd /tmp/work && orca worktree create --repo id:demo-b --name example --json",
    "orca worktree create --repo id:demo-b --name example > /tmp/work/out.json",
    "HEI5ENBUG_WORKSPACE_FOR=user orca worktree create --repo id:demo-b --name example --json",
])
def test_기록기는_훅이_허용하는_형태와_같은_단독_리터럴_생성만_첫_터미널로_기록한다(world, command):
    # Regression: the recorder and the placement hook decided the form separately
    # given
    reply = world.orca("worktree", "create", "--repo", "id:demo-b", "--name", "example")
    handle = world.shell_handles(reply["result"]["worktree"])[0]
    # when
    world.fire("PostToolUse", command, response=reply)
    # then
    recorded = [row["handle"] for row in world.terminal_records()]
    assert recorded == ([handle] if command.startswith("HEI5ENBUG_WORKSPACE_FOR=user") else [])


@pytest.mark.parametrize("condition", ["unused", "typed", "history", "busy", "unreadable", "second",
                                       "retry", "wrong-host", "replaced", "agent"])
def test_터미널_밖에서_작업하기_전에_새_워크트리의_빈_터미널만_닫는다(world, condition):
    # given
    args = ["worktree", "create", "--repo", "id:demo-b", "--name", "example"]
    if condition == "agent":
        args.extend(("--agent", "claude"))
    reply = world.orca(*args)
    wt = reply["result"]["worktree"]
    handle = world.shell_handles(wt)[0]
    command = "orca " + " ".join(args) + " --json" + (" --retry-request demo" if condition == "retry" else "")
    world.edit_terminal(handle, prompt=POWERLINE)
    world.fire("PostToolUse", command, response=reply)
    changes = {"typed": {"typed": "ls"}, "history": {"history": [POWERLINE + "ls"]},
               "busy": {"process": "sleep 20", "screen": [POWERLINE]}, "unreadable": {"readFails": True},
               "wrong-host": {"executionHostId": "ssh:example"}, "replaced": {"ptyId": "pty_replaced"}}
    world.edit_terminal(handle, **changes.get(condition, {}))
    if condition == "second":
        world.add_terminal({"handle": "term_other", "ptyId": "pty_other", "worktreeId": wt["id"]})
    # when
    done = world.terminal_action("close-first", wt["id"])
    world.orca("orchestration", "worker-start", "--worktree", f"id:{wt['id']}", "--agent", "claude", "--spec", "demo")
    # then
    relevant = [call for call in world.calls() if call[:2] in
                (["worktree", "create"], ["terminal", "close"], ["orchestration", "worker-start"])]
    expected = [["worktree", "create"], ["orchestration", "worker-start"]]
    if condition == "unused":
        assert done.returncode == 0, done.stderr
        expected.insert(1, ["terminal", "close"])
        assert relevant[1][2:4] == ["--terminal", handle]
        close = world.calls().index(relevant[1])
        assert world.calls()[close - 1] == ["terminal", "read", "--terminal", handle, "--screen"]
    else:
        assert done.returncode == 1, done.stderr
    assert [call[:2] for call in relevant] == expected


@pytest.mark.parametrize("condition", [
    "ready", "typed", "wrapped", "right-prompt", "busy", "replaced", "unreadable", "protected", "other-session",
])
def test_출력을_읽은_뒤_기록한_셸의_소유권과_빈_프롬프트를_확인하고_닫는다(world, condition):
    """기록한 셸의 프롬프트가 비어 있을 때만 닫고, 줄바꿈이나 오른쪽 프롬프트에 가려진 입력도 보존한다."""
    # given
    terminal = world.created_shell()
    handle = terminal["handle"]
    world.edit_terminal(handle, prompt=POWERLINE, history=[POWERLINE + "echo demo", "demo"])
    world.orca("terminal", "read", "--terminal", handle)
    changes = {"typed": {"typed": "ls"},
               "wrapped": {"screen": ["demo % printf demo", "> "],
                           "tailRows": [{"wrapped": False, "trailingSpaces": 1}, {"wrapped": True}]},
               "right-prompt": {"screen": [POWERLINE + "ls         12:34 \ue0b0"]},
               "busy": {"process": "sleep 20", "screen": [POWERLINE]},
               "replaced": {"ptyId": "pty_replaced"}, "unreadable": {"readFails": True}}
    world.edit_terminal(handle, **changes.get(condition, {}))
    protection = world.terminal_action("keep-terminal", handle) if condition == "protected" else None
    # when
    result = world.terminal_action("close-terminal", handle, "s2" if condition == "other-session" else SESSION)
    world.orca("terminal", "list")
    # then
    if protection:
        assert protection.returncode == 0, protection.stderr
    assert result.returncode == (0 if condition == "ready" else 1), result.stderr
    assert (handle not in world.terminals()) == (condition == "ready")
    if condition == "ready":
        assert world.calls()[-2] == ["terminal", "close", "--terminal", handle]


def first_shell(world, host="local", omitted=None, environment=None, condition=None):
    """Create a worktree whose first shell Orca lists with `omittedHostIds`, fire the hook, and return its parts."""
    args = ["worktree", "create", "--repo", "id:demo-b", "--name", "example"]
    if environment:
        args.extend(("--environment", environment))
    reply = world.orca(*args)
    wt = reply["result"]["worktree"]
    handle = world.shell_handles(wt)[0]
    state = world.state()
    state["omittedHostIds"] = omitted or []
    next(row for row in state["worktrees"] if row["id"] == wt["id"])["executionHostId"] = host
    next(row for row in state["terminals"] if row["handle"] == handle)["executionHostId"] = host
    world.save_state(state)
    world.edit_terminal(handle, prompt=POWERLINE)
    reply["result"]["worktree"]["executionHostId"] = host
    world.fire("PostToolUse", "orca " + " ".join(args) + " --json", response=reply)
    changes = {"typed": {"typed": "ls"}, "history": {"history": [POWERLINE + "ls"]},
               "agent": {"agentIdentity": "claude", "screen": ["claude ready"]}}
    world.edit_terminal(handle, **changes.get(condition, {}))
    return wt, handle


@pytest.mark.parametrize("omitted", [[], ["runtime:demo"], ["runtime:demo", "ssh:demo"]])
def test_페어링된_서버가_목록에서_빠져도_로컬_워크트리의_첫_셸은_기록되고_닫힌다(world, omitted):
    # Regression: the list was rejected whenever any host was omitted, so a machine with a paired server never
    # recorded the first shell and `close-first` left the blank tab open
    # given / when
    wt, handle = first_shell(world, omitted=omitted)
    done = world.terminal_action("close-first", wt["id"])
    # then
    assert [row["handle"] for row in world.terminal_records()] == ([] if done.returncode == 0 else [handle])
    assert done.returncode == 0, done.stderr
    assert handle not in world.terminals()


@pytest.mark.parametrize("omitted", [["local"], ["local", "runtime:demo"]])
def test_목록이_워크트리를_가진_호스트를_빠뜨리면_첫_셸은_열어_두고_이유를_한_줄로_알린다(world, omitted):
    # Regression: the helper printed nothing when it kept the shell open
    # given / when
    wt, handle = first_shell(world, omitted=omitted)
    done = world.terminal_action("close-first", wt["id"])
    # then
    assert done.returncode == 1 and handle in world.terminals() and done.stdout == ""
    assert len(done.stderr.strip().splitlines()) == 1
    assert "close-first did nothing" in done.stderr and "omits" in done.stderr and "local" in done.stderr


@pytest.mark.parametrize("omitted,closed", [(["local"], True), (["local", "ssh:demo"], True), (["runtime:demo"], False)])
def test_다른_호스트의_워크트리는_그_호스트가_빠졌을_때만_목록을_받지_않는다(world, omitted, closed):
    # Regression: a worktree on a paired server, read with --environment, was judged by the local host's absence
    # given / when
    wt, handle = first_shell(world, host="runtime:demo", omitted=omitted, environment="demo")
    done = world.terminal_action("close-first", wt["id"])
    # then
    assert (done.returncode == 0) == closed, done.stderr
    assert (handle not in world.terminals()) == closed
    if not closed:
        assert len(done.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize("condition", ["typed", "history", "agent"])
@pytest.mark.parametrize("omitted", [["runtime:demo"], ["local"]])
def test_명령을_돌렸거나_입력이_있거나_에이전트가_도는_첫_터미널은_어느_목록에서도_열려_있다(world, omitted, condition):
    # given
    wt, handle = first_shell(world, omitted=omitted, condition=condition)
    # when
    done = world.terminal_action("close-first", wt["id"])
    # then
    assert done.returncode == 1 and handle in world.terminals()
    assert len(done.stderr.strip().splitlines()) == 1


def test_닫지_못한_close_terminal과_keep_terminal과_기록_없는_대상은_멈춘_검사를_한_줄로_알린다(world):
    # Regression: each helper returned 1 and printed nothing, so a session could not tell why a tab stayed open
    # given
    handle = world.created_shell()["handle"]
    world.edit_terminal(handle, typed="ls")
    # when
    typed = world.terminal_action("close-terminal", handle)
    unknown_first = world.terminal_action("close-first", "demo::/tmp/work/none")
    unknown_keep = world.terminal_action("keep-terminal", "term_unknown")
    kept = world.terminal_action("close-terminal", world.created_shell()["handle"], "s2")
    # then
    for done, verb in ((typed, "close-terminal"), (unknown_first, "close-first"), (unknown_keep, "keep-terminal"),
                       (kept, "close-terminal")):
        assert done.returncode == 1 and done.stdout == "", verb
        assert len(done.stderr.strip().splitlines()) == 1 and f"{verb} did nothing" in done.stderr, done.stderr
    assert "empty prompt" in typed.stderr
    assert handle in world.terminals()


def test_같은_생성_결과를_재시도로_받으면_첫_터미널을_닫지_않는다(world):
    # given
    command = "orca worktree create --repo id:demo-b --name example --json"
    reply = world.orca("worktree", "create", "--repo", "id:demo-b", "--name", "example")
    wt = reply["result"]["worktree"]
    handle = world.shell_handles(wt)[0]
    world.fire("PostToolUse", command, response=reply)
    world.fire("PostToolUse", command + " --retry-request demo", response=reply)
    # when
    done = world.terminal_action("close-first", wt["id"])
    # then
    assert done.returncode == 1
    assert handle in world.terminals()


def test_턴_끝에는_프로세스가_끝난_기록된_셸을_주_클론에서도_닫는다(world):
    # given
    handle = world.created_shell()["handle"]
    protected = world.created_shell()["handle"]
    replaced = world.created_shell()["handle"]
    wrapped = world.created_shell()["handle"]
    world.edit_terminal(handle, prompt=POWERLINE, history=[POWERLINE + "echo demo", "demo"], process="sleep 20")
    world.edit_terminal(replaced, ptyId="pty_replaced")
    world.edit_terminal(wrapped, screen=["demo % printf demo ", "> "],
                        tailRows=[{"wrapped": False}, {"wrapped": True}])
    deferred = world.terminal_action("close-terminal", handle)
    keep = world.terminal_action("keep-terminal", protected)
    world.edit_terminal(handle, process=None)
    world.add_terminal({"handle": "term_unowned", "worktreeId": world.state()["worktrees"][0]["id"],
                        "prompt": POWERLINE, "history": [POWERLINE + "echo demo", "demo"]})
    # when
    world.end_turn()
    # then
    assert deferred.returncode == 1
    assert keep.returncode == 0
    assert handle not in world.terminals()
    assert {protected, replaced, wrapped, "term_unowned", "term_demo_a", "term_sender"} <= world.terminals()
    assert world.repo.exists()


def test_답변에서_사용자에게_보라고_한_터미널은_이후에도_남는다(world):
    # given
    handle = world.created_shell()["handle"]
    other = world.created_shell()["handle"]
    # when
    world.end_turn(last_assistant_message=f"Look at the output in `{handle}`.")
    # then
    assert other not in world.terminals()
    assert handle in world.terminals()
    assert any(row.get("keep") for row in world.terminal_records() if row["handle"] == handle)


def test_작업이_끝난_워크트리에서_기록한_셸의_이전_출력이_정리를_막지_않는다(world):
    # given
    wt = world.r1()
    handle = world.created_shell(f"id:{wt['id']}")["handle"]
    world.edit_terminal(handle, prompt=POWERLINE, history=[POWERLINE + "echo demo", "demo"])
    # when
    world.end_turn()
    # then
    assert handle not in world.terminals()
    assert not world.present(wt)


def test_푸시했어도_병합되지_않은_작업트리는_내용_검사_사유와_함께_남긴다(world):
    # given
    wt = world.r1(merged=False)
    before = world.shell_handles(wt)
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.shell_handles(wt) == before
    assert world.reasons()["1"] == "content"


def test_병합을_기다리던_작업트리는_다음_만료_시점에_사라진다(world):
    # given
    wt = world.r1(merged=False)
    fake_pull_request(world, state="OPEN", target="main")
    world.end_turn()
    assert world.present(wt)
    world.squash(wt)
    fake_pull_request(world, state="MERGED", target="main")
    results_path = orca_cleanup_state.result_path(world.hook_state_path())
    results = world.result()
    results["entries"]["1"]["retry_at"] = time.time() - 1
    orca_cleanup_state.write_results(results_path, results)
    # when
    result = subprocess.run([sys.executable, "-B", str(CLEANUP), str(world.hook_state_path()), "--recheck"],
                            env={**os.environ, **world.env}, capture_output=True, text=True, timeout=20)
    # then
    assert result.returncode == 0
    assert not world.present(wt) and BRANCH in world.remote_branch()


def test_같은_저장소의_유휴_작업공간은_원격_브랜치를_지운_뒤에도_정리한다(world):
    # given
    wt = world.create(repo="demo-a", record=False)
    git(wt["path"], "push", "-qu", "origin", BRANCH)
    git(wt["path"], "push", "-q", "origin", "--delete", BRANCH)
    shell = world.shell_handles(wt)[0]
    # when
    world.end_turn()
    # then
    assert not world.present(wt) and shell not in world.terminals()
    assert not git(world.repo, "branch", "--list", BRANCH)


@pytest.mark.parametrize("obstacle", [
    pytest.param("typed", id="입력_중인_셸을_지킨다"),
    pytest.param("process", id="셸을_닫아도_별도_프로세스가_있으면_작업공간을_지킨다"),
    pytest.param("dispatch", id="실패한_Dispatch가_있는_작업공간을_지킨다"),
    pytest.param("chat", id="터미널_없는_채팅이_열린_작업공간을_지킨다"),
])
def test_유휴_후보도_실행_중인_작업이나_실패한_Dispatch가_있으면_정리하지_않는다(world, obstacle):
    # given
    wt = world.create(repo="demo-a", record=False)
    shell = world.shell_handles(wt)[0]
    if obstacle == "typed":
        world.edit_terminal(shell, draft="git sta")
    elif obstacle == "process":
        world.processes.append(subprocess.Popen(["sleep", "60"], cwd=wt["path"]))
    else:
        state = world.state()
        if obstacle == "chat":
            state["agents"] = [{"kind": "chat", "state": "done", "worktreeId": wt["id"]}]
        else:
            state["dispatches"] = [{"workspace": wt["id"], "state": "failed"}]
        world.save_state(state)
    # when
    world.end_turn()
    # then
    assert world.present(wt)
    assert (shell not in world.terminals()) == (obstacle == "process")
    assert world.reasons()[f"idle:{wt['id']}"] == {
        "typed": "terminal", "process": "process", "dispatch": "dispatch", "chat": "agent-open",
    }[obstacle]


def test_새_깃_작업트리만_기록하며_병합된_작업트리와_로컬_브랜치를_함께_지운다(world):
    # given
    merged = world.work / "demo-d"
    existing = world.work / "demo-e"
    existing.mkdir()
    (existing / "keep").touch()
    assert world.git_tool("worktree", "add", str(merged), "-b", "feature/demo-d").returncode == 0
    assert world.git_tool("worktree", "add", str(existing), "-b", "feature/demo-e").returncode != 0
    assert world.git_tool("push", "origin", "main").returncode == 0
    # when
    world.end_turn()
    # then
    assert not merged.exists() and not git(world.repo, "branch", "--list", "feature/demo-d")
    assert (existing / "keep").exists()
    assert all("demo-e" not in str(entry) for entry in world.result()["entries"].values())


def test_등록된_배시_훅은_분리된_작업트리를_기록하고_기록할_수_없는_형태는_실행_전에_막는다(world):
    # given
    detached, denied, existing = world.work / "detached", world.work / "denied", world.work / "demo-e"
    existing.mkdir()
    assert world.git_tool("worktree", "add", "--detach", str(detached), registered=True).returncode == 0
    commands = {
        "compound": f"cd {world.repo} && git worktree add {denied} -b feature/denied",
        "variable": f'W={denied}; git worktree add "$W" -b feature/denied',
        "existing": shlex.join(["git", "worktree", "add", "--detach", str(existing), "HEAD"]),
    }
    # when
    denials = {name: world.fire("PreToolUse", registered=True, tool_name="Bash", tool_input={"command": command},
                                tool_use_id=name) for name, command in commands.items()}
    # then
    for name, denial in denials.items():
        assert denial.output["hookSpecificOutput"]["permissionDecision"] == "deny", name
    state = orca_status_hook.State.read(world.hook_state_path())
    assert len(state.git_items) == 1 and state.git_items[0]["path"] == str(detached)
    assert not state.git_pre or all(name not in state.git_pre for name in commands)
    assert world.git_tool("merge", "--ff-only", "HEAD", registered=True).returncode == 0
    world.end_turn(registered=True)
    assert not detached.exists() and not denied.exists() and existing.exists()
    assert not git(world.repo, "branch", "--list", "feature/denied")


def test_브랜치를_만드는_git_워크트리는_오르카_작업공간_없이_기록되어_병합되면_워크트리와_브랜치가_지워진다(world):
    # given
    created = world.work / "demo-a-wt"
    # when
    done = world.git_tool("worktree", "add", str(created), "-b", "feature/ABC-1", "main", registered=True)
    # then
    assert done.returncode == 0
    assert not [call for call in world.calls() if call[:2] == ["worktree", "create"]]
    assert [item["path"] for item in orca_status_hook.State.read(world.hook_state_path()).git_items] == [str(created)]
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.end_turn(registered=True)
    assert not created.exists() and not git(world.repo, "branch", "--list", "feature/ABC-1")


def test_git이_느려도_명령_실행_전_기록을_마쳐_만든_워크트리를_남긴다(world):
    # given
    created, stub = world.work / "demo-a-slow", world.work / "slow-bin"
    stub.mkdir()
    (stub / "git").write_text(f'#!/bin/sh\nsleep 0.7\nexec {shlex.quote(shutil.which("git"))} "$@"\n', encoding="utf-8")
    (stub / "git").chmod(0o755)
    tool = {"tool_name": "Bash", "tool_input": {"command": f"git worktree add {created} -b feature/ABC-1 main"}, "tool_use_id": "slow"}
    # when
    world.fire("PreToolUse", registered=True, env={"PATH": f"{stub}:{world.env['PATH']}"}, **tool)
    # then
    assert [item["path"] for item in orca_status_hook.State.read(world.hook_state_path()).git_pre.values()] == [str(created)]


@pytest.mark.parametrize("options", [("-q", "-B", "feature/ABC-1"), ("--track", "-b", "feature/ABC-1"),
                                     ("--quiet", "-b", "feature/ABC-1", "--no-track")])
def test_다른_유효한_옵션을_쓴_git_워크트리_추가도_기록하고_새_브랜치만_지운다(world, options):
    # given
    created = world.work / "demo-a-opt"
    # when
    done = world.git_tool("worktree", "add", *options, str(created), "main", registered=True)
    # then
    assert done.returncode == 0, done.stderr
    assert [item["path"] for item in orca_status_hook.State.read(world.hook_state_path()).git_items] == [str(created)]
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.end_turn(registered=True)
    assert not created.exists() and not git(world.repo, "branch", "--list", "feature/ABC-1")


def test_이미_있던_브랜치를_다시_가리킨_B_옵션_워크트리는_지워도_그_브랜치는_지우지_않는다(world):
    # given
    git(world.repo, "branch", "feature/ABC-1")
    created = world.work / "demo-a-reset"
    # when
    done = world.git_tool("worktree", "add", "-q", "-B", "feature/ABC-1", str(created), "main", registered=True)
    # then
    assert done.returncode == 0, done.stderr
    items = orca_status_hook.State.read(world.hook_state_path()).git_items
    assert [(item["path"], item.get("branch")) for item in items] == [(str(created), None)]
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.end_turn(registered=True)
    assert not created.exists()
    assert git(world.repo, "branch", "--list", "feature/ABC-1")


def test_git이_기존_빈_경로를_재사용하는_명령은_실행_전에_막고_기록하지_않는다(world):
    # given
    existing = world.work / "demo-e"
    existing.mkdir()
    command = shlex.join(["git", "worktree", "add", "--detach", str(existing)])
    # when
    denial = world.fire("PreToolUse", registered=True, tool_name="Bash", tool_input={"command": command},
                        tool_use_id="existing")
    world.end_turn(registered=True)
    # then
    assert denial.output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "already exists" in denial.output["hookSpecificOutput"]["permissionDecisionReason"]
    assert existing.exists()
    assert not orca_status_hook.State.read(world.hook_state_path()).git_items


def test_훅은_기록기가_받지_않는_기존_빈_경로_재사용도_기록하지_않는다(world):
    # given
    existing = world.work / "demo-e"
    existing.mkdir()
    # when
    assert world.git_tool("worktree", "add", "--detach", str(existing)).returncode == 0
    assert world.git_tool("merge", "--ff-only", "HEAD").returncode == 0
    world.end_turn()
    # then
    assert existing.exists()
    assert not orca_status_hook.State.read(world.hook_state_path()).git_items


def test_새_로컬_브랜치는_남은_커밋이_있으면_내용_검사_사유와_함께_지킨다(world):
    # given
    git(world.repo, "switch", "-qc", "scratch")
    (world.repo / "local.txt").write_text("local", encoding="utf-8")
    git(world.repo, "add", "local.txt")
    git(world.repo, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "Local")
    assert world.git_tool("branch", "feature/demo-f").returncode == 0
    git(world.repo, "switch", "-q", "main")
    assert world.git_tool("push", "origin", "main").returncode == 0
    # when
    world.end_turn()
    # then
    assert git(world.repo, "branch", "--list", "feature/demo-f")
    assert any("feature/demo-f" in n["text"] and "content" in n["text"] for n in world.result()["notices"])


def test_검증과_삭제_사이에_커밋이_바뀌면_로컬_브랜치를_지킨다(world):
    # given
    branch = "feature/race"
    assert world.git_tool("branch", branch).returncode == 0
    git(world.repo, "switch", "-qc", "scratch")
    (world.repo / "new.txt").write_text("new work", encoding="utf-8")
    git(world.repo, "add", "new.txt")
    git(world.repo, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "New work")
    new = git(world.repo, "rev-parse", "HEAD")
    git(world.repo, "switch", "-q", "main")
    assert world.git_tool("merge", "--ff-only", "HEAD").returncode == 0
    real_git = shlex.quote(shutil.which("git"))
    script = world.work / "fake-bin" / "git"
    script.write_text(
        f'#!/bin/sh\ncase " $* " in *" update-ref -d refs/heads/{branch} "*)\n'
        f'  {real_git} -C {shlex.quote(str(world.repo))} update-ref refs/heads/{branch} {new};;\n'
        f'esac\nexec {real_git} "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    # when
    world.end_turn()
    # then
    assert git(world.repo, "rev-parse", branch) == new
    assert "changed" in world.reasons().values()


def test_새_후보나_기다리는_작업이_없는_턴에서는_git을_실행하지_않는다(world, tmp_path):
    # given
    log = tmp_path / "git-calls"
    script = world.work / "fake-bin" / "git"
    script.write_text(f"#!/bin/sh\necho called >> {shlex.quote(str(log))}\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    # when
    world.end_turn()
    # then
    assert not log.exists()


def fake_pull_request(world, *, state, target):
    binary = world.work / "fake-bin"
    real_git = shutil.which("git")
    proxy = binary / "git"
    proxy.write_text(
        f'#!/bin/sh\ncase " $* " in *" remote get-url -- origin "*) echo https://example.com/demo/repo.git; exit 0;; esac\n'
        f'exec {shlex.quote(real_git)} "$@"\n', encoding="utf-8")
    gh = binary / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '%s\\n' '{json.dumps({'baseRefName': target, 'state': state})}'\n", encoding="utf-8")
    proxy.chmod(0o755)
    gh.chmod(0o755)


def test_열린_PR의_푸시된_작업은_내용_검사에서_실패해_워크트리를_지킨다(world):
    # given
    wt = world.r1(merged=False)
    fake_pull_request(world, state="OPEN", target="main")
    # when
    result, shell = world.goal_exit(wt)
    # then
    assert result.returncode == 0, result.stderr
    assert world.present(wt) and world.shell_handles(wt) == [shell]
    assert world.reasons()["1"] == "content"


def test_기본_브랜치에_같은_내용이_있어도_PR이_열려_있으면_정리하지_않는다(world):
    # given
    wt = world.r1()
    shell = world.shell_handles(wt)
    fake_pull_request(world, state="OPEN", target="main")
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.shell_handles(wt) == shell
    assert world.reasons()["1"] == "pull-request"


def test_PR의_develop에만_병합된_작업트리와_로컬_브랜치를_지운다(world):
    # given
    clone = world.work / "demo-b"
    git(clone, "branch", "develop", "main")
    wt = world.r1(merged=False)
    world.squash(wt, "develop")
    fake_pull_request(world, state="MERGED", target="develop")
    # when
    world.end_turn()
    # then
    assert not world.present(wt) and not world.local_branch(wt)
    assert any("origin/develop" in item["text"] for item in world.result()["notices"])


@pytest.mark.parametrize("owned", [True, False])
def test_목표를_보고한_자식은_시작_세션의_다음_턴_없이_종료하고_소유한_작업트리만_정리한다(world, owned):
    # given
    wt = world.create(agent=True, record=owned)
    world.work_in(wt, record=owned)
    world.squash(wt)
    # when
    result, handle = world.goal_exit(wt)
    # then
    assert result.returncode == 0, result.stderr
    assert world.present(wt) is not owned
    assert (handle in world.terminals()) is not owned
    assert bool(world.local_branch(wt)) is not owned
    assert BRANCH in world.remote_branch()


def make_fork_clone(world) -> Path:
    """Give demo-b an `upstream` remote that names another repository, so `origin` is a fork of it."""
    clone = world.work / "demo-b"
    upstream = world.work / "demo-b-upstream.git"
    shutil.copytree(world.work / "demo-b-origin.git", upstream)
    git(clone, "remote", "add", "upstream", str(upstream))
    git(clone, "fetch", "-q", "upstream")
    return clone


def squash_into_upstream(world, wt) -> None:
    """Merge the work into `upstream/main` only, leaving the fork's `origin/main` without it."""
    clone = world.work / "demo-b"
    branch = wt["branch"].removeprefix("refs/heads/")
    git(clone, "fetch", "-q", "origin")
    git(clone, "switch", "-q", "-c", "maintainer-main", "upstream/main")
    git(clone, "merge", "--squash", f"origin/{branch}")
    git(clone, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "Squash")
    git(clone, "push", "-q", "upstream", "maintainer-main:main")
    git(clone, "switch", "-q", "main")
    git(clone, "branch", "-q", "-D", "maintainer-main")
    assert git(clone, "rev-parse", "origin/main") != git(clone, "rev-parse", "upstream/main")


def test_포크_클론에서_업스트림에만_병합된_작업의_워크트리와_로컬_브랜치를_지운다(world):
    """Regression: the hook judged against origin/main, so work merged only into upstream stayed forever."""
    # given
    make_fork_clone(world)
    wt = world.r1(merged=False)
    squash_into_upstream(world, wt)
    # when
    world.end_turn()
    # then
    assert not world.present(wt) and not world.local_branch(wt)
    assert any("upstream/main" in item["text"] for item in world.result()["notices"])


def test_포크_클론에서_포크_기본_브랜치에만_병합된_작업은_내용_검사로_지킨다(world):
    """The owner decided that work only in the fork's default branch may still go upstream, so the worktree stays."""
    # given
    make_fork_clone(world)
    wt = world.r1()
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.reasons()["1"] == "content"


def test_포크_클론에서_업스트림_가져오기가_실패하면_포크에_작업이_있어도_지킨다(world):
    """Regression guard: a failed upstream fetch never falls back to origin, so the check is unreadable."""
    # given
    clone = make_fork_clone(world)
    wt = world.r1()
    git(clone, "remote", "set-url", "upstream", str(world.work / "missing.git"))
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.reasons()["1"] == "fetch"


def test_포크_클론에서_포크로_푸시하지_않은_커밋이_있으면_업스트림에_병합돼_있어도_지킨다(world):
    """The push check keeps using the branch's tracking branch in the fork."""
    # given
    make_fork_clone(world)
    wt = world.r1(merged=False)
    squash_into_upstream(world, wt)
    path = Path(wt["path"])
    (path / "more.txt").write_text("m", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "-c", "user.name=D", "-c", "user.email=d@example.com", "commit", "-q", "-m", "more")
    # when
    world.end_turn()
    # then
    assert world.present(wt) and world.reasons()["1"] == "unpushed"


STAGE_EVENT = {"hook_event_name": "PostToolUse", "session_id": SESSION, "tool_name": "Bash",
               "tool_input": {"command": "git push origin main"}, "tool_use_id": "git-push-event",
               "tool_response": {"output": "Chunk ID: demo\nProcess exited with code 0\nOutput:\n"}}


def log_fetches(world) -> Path:
    """Put a Git wrapper first on the hook's path that records each `git fetch` and then runs the real Git."""
    log = world.work / "fetch-calls"
    script = world.work / "fake-bin" / "git"
    script.write_text(f'#!/bin/sh\ncase " $* " in *" fetch "*) echo fetch >> {shlex.quote(str(log))};; esac\n'
                      f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    script.chmod(0o755)
    return log


def fetch_count(log: Path) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


def rerun_cleanup(world) -> None:
    """Make every kept entry due and start the detached run's script once, as a later run would."""
    results = world.result()
    for entry in results["entries"].values():
        if entry.get("state") == "kept":
            entry["retry_at"] = time.time() - 1
    orca_cleanup_state.write_results(orca_cleanup_state.result_path(world.hook_state_path()), results)
    done = subprocess.run([sys.executable, "-B", str(CLEANUP), str(world.hook_state_path())],
                          env={**os.environ, **world.env}, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def kept_git_only_worktree(world) -> tuple[Path, Path]:
    """Record a merged Git-only worktree with a process inside it, and let the push event start the first run."""
    created = world.work / "demo-p"
    log = log_fetches(world)
    assert world.git_tool("worktree", "add", str(created), "-b", "feature/demo-p", "main").returncode == 0
    world.processes.append(subprocess.Popen(["sleep", "60"], cwd=created))
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.wait_run()
    return created, log


@pytest.mark.parametrize("marker", [True, False])
def test_성공한_푸시_이벤트는_Stop_없이_정리_실행을_한_번만_시작하고_Orca_터미널_표지가_없으면_시작하지_않는다(
        world, monkeypatch, marker):
    # given
    created = world.work / "demo-p"
    assert world.git_tool("worktree", "add", str(created), "-b", "feature/demo-p", "main").returncode == 0
    starts = []
    monkeypatch.setattr(orca_cleanup_state, "start_run", lambda *args, **kwargs: starts.append(args) or True)
    for name, value in world.env.items():
        monkeypatch.setenv(name, value)
    for name in ("HEI5ENBUG_ASSIGNED_ROLE", "HEI5ENBUG_PARENT_SESSION"):
        monkeypatch.delenv(name, raising=False)
    if not marker:
        monkeypatch.delenv("ORCA_USER_DATA_PATH")
    # when
    orca_status_hook.handle({**STAGE_EVENT, "cwd": str(world.repo)})
    # then
    assert len(starts) == (1 if marker else 0)


def test_푸시_직후_Stop_없이_소유한_병합된_Git_전용_작업트리가_제거된다(world):
    # given
    created = world.work / "demo-p"
    assert world.git_tool("worktree", "add", str(created), "-b", "feature/demo-p", "main").returncode == 0
    # when
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.wait_run()
    # then
    assert not created.exists() and not git(world.repo, "branch", "--list", "feature/demo-p")
    assert not git(world.repo, "worktree", "list", "--porcelain").count("demo-p")
    assert world.result()["entries"]["1"]["state"] == "removed"


def test_코덱스가_출력_글만_넘겨도_만든_작업트리를_기록하고_푸시_직후_제거한다(world):
    """Codex 0.179.0은 PostToolUse에 명령 출력 글만 넘긴다. 그래도 생성을 기록하고 단계 종료 명령 직후 정리한다."""
    # given
    created = world.work / "demo-p"
    assert world.git_tool("worktree", "add", str(created), "-b", "feature/demo-p", "main", codex_text=True).returncode == 0
    # when
    assert world.git_tool("push", "origin", "main", codex_text=True).returncode == 0
    world.wait_run()
    # then
    assert not created.exists() and not git(world.repo, "branch", "--list", "feature/demo-p")
    assert world.result()["entries"]["1"]["state"] == "removed"


def test_코덱스_출력_글에_실패가_보이면_다른_세션이_만든_작업트리를_기록하지_않는다(world):
    """같은 경로와 브랜치를 다른 세션이 먼저 만들어 이 세션의 생성이 fatal로 실패하면, 출력 글만 넘어와도 그
    작업트리를 이 세션 것으로 기록하지 않아 푸시 뒤에도 지우지 않는다."""
    # given
    taken = world.work / "demo-q"
    world.fire("PreToolUse", cwd=world.repo, env={"PLUGIN_ROOT": str(REPO_ROOT)}, tool_name="Bash",
               tool_input={"command": shlex.join(["git", "worktree", "add", str(taken), "-b", "feature/demo-q", "main"])},
               tool_use_id="git-race")
    git(world.repo, "worktree", "add", str(taken), "-b", "feature/demo-q", "main")
    # when
    world.fire("PostToolUse", cwd=world.repo, env={"PLUGIN_ROOT": str(REPO_ROOT)}, tool_name="Bash",
               tool_input={"command": shlex.join(["git", "worktree", "add", str(taken), "-b", "feature/demo-q", "main"])},
               tool_use_id="git-race", tool_response="Preparing worktree (new branch 'feature/demo-q')\n"
               "fatal: a branch named 'feature/demo-q' already exists\n")
    assert world.git_tool("push", "origin", "main", codex_text=True).returncode == 0
    world.wait_run()
    # then
    assert taken.exists() and git(world.repo, "branch", "--list", "feature/demo-q")


def test_같은_푸시_이벤트를_되풀이해도_두_번째는_아무것도_하지_않고_오류도_없다(world):
    # given
    created = world.work / "demo-p"
    log = log_fetches(world)
    assert world.git_tool("worktree", "add", str(created), "-b", "feature/demo-p", "main").returncode == 0
    assert world.git_tool("push", "origin", "main").returncode == 0
    world.wait_run()
    fetched, notices = fetch_count(log), world.result()["notices"]
    # when
    again = world.fire("PostToolUse", cwd=world.repo, **{key: value for key, value in STAGE_EVENT.items()
                                                         if key not in ("hook_event_name", "session_id")})
    world.wait_run()
    # then
    assert again.code == 0 and not again.error
    assert fetch_count(log) == fetched and world.result()["notices"] == notices


def test_변하지_않은_지문의_두_번째_실행은_가져오기를_다시_하지_않고_삭제_직전_검사는_새로_돌린다(world):
    # given
    created, log = kept_git_only_worktree(world)
    assert created.exists() and "process" in world.reasons().values() and fetch_count(log) == 1
    # when
    rerun_cleanup(world)
    # then
    assert created.exists() and "process" in world.reasons().values() and fetch_count(log) == 1
    # when
    world.processes.pop().kill()
    rerun_cleanup(world)
    # then
    assert not created.exists() and fetch_count(log) == 1


@pytest.mark.parametrize("change", ["head", "age", "base"])
def test_작업트리_HEAD나_기반_참조가_바뀌거나_분석이_삼십_분보다_오래되면_가져오기와_분석을_다시_한다(world, change):
    # given
    created, log = kept_git_only_worktree(world)
    assert fetch_count(log) == 1
    results = world.result()
    if change == "head":
        git(created, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-q", "--allow-empty",
            "-m", "More")
    elif change == "age":
        for cached in results["analysis"].values():
            cached["at"] = time.time() - 31 * 60
        orca_cleanup_state.write_results(orca_cleanup_state.result_path(world.hook_state_path()), results)
    else:
        (world.repo / "other.txt").write_text("x\n", encoding="utf-8")
        git(world.repo, "add", "other.txt")
        git(world.repo, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "Other")
        git(world.repo, "push", "-q", "origin", "main")
        git(world.repo, "fetch", "-q", "origin")
        git(created, "fetch", "-q", "origin")
    before = fetch_count(log)
    # when
    rerun_cleanup(world)
    # then
    assert fetch_count(log) == before + 1


def test_분석_기록은_결과_파일에_함께_저장되고_오십_개까지만_남는다(world):
    # given
    path = orca_cleanup_state.result_path(world.hook_state_path())
    many = {f"key-{index}": {"at": float(index), "fingerprint": {"head": "a"}, "proof": {"base": "b"}}
            for index in range(80)}
    orca_cleanup_state.write_results(path, {"entries": {}, "notices": [], "removed": [], "analysis": many})
    # when
    results = orca_cleanup_state.read_results(path)
    # then
    assert len(results["analysis"]) == orca_cleanup_state.MAX_RECORDS
    assert "key-79" in results["analysis"] and "key-0" not in results["analysis"]
