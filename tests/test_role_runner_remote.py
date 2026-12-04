"""가짜 orca와 가짜 메모리 수치로 QA·작업자 실행의 무거운 명령이 원격 계산 규칙대로 놓이는지 확인한다."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from contextlib import suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import remote_compute  # noqa: E402
import role_runner  # noqa: E402
import role_runner_remote as remote  # noqa: E402
from role_runner_child import run_child  # noqa: E402
from role_runner_config import REMOTE_MAILBOX_ENV, Run, RunnerError, UsageError  # noqa: E402
from role_runner_prompt import compose  # noqa: E402
from role_runner_remote_host import remote_script  # noqa: E402
from role_runner_scratch import listed_sources  # noqa: E402

CLIENT = SCRIPTS / "role_runner_remote_client.py"
RUNNER = SCRIPTS / "role_runner.py"
BUILD = "sh gradlew build"
PAIRED = {"kind": "environment", "id": "runtime-demo", "name": "demo-remote", "selector": "--environment demo-remote"}
LOCAL = {"kind": "local", "id": "local", "name": "demo-local", "selector": "--host local"}
REMOTE_MIB = 24 * 1024
GRADLE = """\
echo "A=$(cat src/A.kt)"
echo "B=$(cat src/B.kt)"
[ -e .env ] && echo ENV-LEAK
echo "$PWD" >> "$RUN_LOG"
if [ "$RUN_WHERE" = local ]; then
  : > "$STARTED"
  if [ -n "$KILL_LOCAL" ]; then kill -9 $$; fi
  while [ -n "$HOLD_LOCAL" ] && [ ! -e "$RELEASE" ]; do sleep 0.05; done
fi
echo build-done
"""
FAKE_ORCA = """#!{python}
import json, os, subprocess, sys
from pathlib import Path

state = Path(os.environ["FAKE_ORCA_STATE"])
args = sys.argv[1:]
with open(state / "calls.jsonl", "a") as log:
    log.write(json.dumps(args) + "\\n")
operation = args[:2]
pending = state / "input.txt"
output = state / "output.json"


def value(flag):
    return args[args.index(flag) + 1] if flag in args else None


if args == ["host", "list", "--json"]:
    print(json.dumps({{"ok": True, "result": {{"hosts": json.loads(os.environ["DEMO_HOSTS"])}}}}))
elif args == ["diagnostics", "memory", "--environment", "runtime-demo", "--json"]:
    available = int(os.environ["DEMO_REMOTE_MIB"]) * 1024 * 1024
    print(json.dumps({{"ok": True, "result": {{"host": {{"availableMemory": available}}}}}}))
elif operation == ["terminal", "create"]:
    print(json.dumps({{"result": {{"terminal": {{"handle": "term_demo-remote"}}}}}}))
elif operation == ["terminal", "send"]:
    with pending.open("a") as typed:
        typed.write(value("--text") + ("\\n" if "--enter" in args else ""))
    print(json.dumps({{"result": {{"ok": True}}}}))
elif operation == ["terminal", "read"]:
    lines = json.loads(output.read_text()) if output.exists() else []
    if pending.exists():
        typed = pending.read_text()
        pending.unlink()
        env = {{**os.environ, "TMPDIR": os.environ["FAKE_REMOTE_TMP"], "PATH": os.environ["FAKE_REMOTE_PATH"]}}
        env.pop("RUN_WHERE", None)
        zsh = env.get("FAKE_REMOTE_ZSH")
        argv = [zsh, "-f", "-i", "-o", "BANG_HIST"] if zsh else ["/bin/sh"]
        ran = subprocess.run(argv, input=typed, capture_output=True, text=True,
                             env=env, cwd=os.environ["FAKE_REMOTE_TMP"])
        lines.extend([*typed.splitlines(), *(ran.stdout + ran.stderr).splitlines()])
        output.write_text(json.dumps(lines))
    cursor = value("--cursor")
    tail = lines[-1:] if cursor is None else lines[int(cursor):]
    print(json.dumps({{"result": {{"terminal": {{"handle": "term_demo-remote", "tail": tail,
                                              "nextCursor": len(lines), "latestCursor": len(lines)}}}}}}))
elif operation == ["terminal", "close"]:
    if os.environ.get("FAKE_ORCA_CLOSE_FAIL"):
        sys.exit(1)
    print(json.dumps({{"result": {{"closed": True}}}}))
else:
    sys.exit(2)
"""


@pytest.fixture
def world(tmp_path, monkeypatch):
    """작업 저장소, 가짜 원격 호스트, 가짜 orca, 메모리 수치를 갖춘 시험 환경이다."""
    repo = tmp_path / "demo-app"
    (repo / "src").mkdir(parents=True)
    (repo / "build.gradle.kts").write_text("plugins {}\n")
    (repo / "gradlew").write_text(GRADLE)
    (repo / "src" / "A.kt").write_text("original A\n")
    git = ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "-C", str(repo), "add", "."], check=True)
    subprocess.run([*git, "-C", str(repo), "commit", "-qm", "demo"], check=True)
    (repo / "src" / "A.kt").write_text("edited A\n")
    (repo / "src" / "B.kt").write_text("new B\n")
    (repo / ".env").write_text("DEMO_TOKEN=fictional\n")
    shared, remote_tmp, remote_bin, orca_bin, state = (tmp_path / name for name in (
        "shared", "remote-tmp", "remote-bin", "orca-bin", "orca-state"))
    for folder in (shared, remote_tmp, remote_bin, orca_bin, state):
        folder.mkdir()
    lsof = remote_bin / "lsof"
    lsof.write_text(
        '#!/bin/sh\n'
        'if [ -n "$FAKE_LSOF_EXIT" ]; then exit "$FAKE_LSOF_EXIT"; fi\n'
        'echo "$PPID"\n'
        '[ -n "$FAKE_LSOF_PID" ] && echo "$FAKE_LSOF_PID"\n'
        '[ -n "$FAKE_LSOF_WARNING" ] && echo "check incomplete" >&2\n'
        'exit 0\n'
    )
    lsof.chmod(0o755)
    orca = orca_bin / "orca"
    orca.write_text(FAKE_ORCA.format(python=sys.executable))
    orca.chmod(0o755)
    monkeypatch.setenv("PATH", str(orca_bin), prepend=os.pathsep)
    monkeypatch.setenv("FAKE_ORCA_STATE", str(state))
    monkeypatch.setenv("FAKE_REMOTE_TMP", str(remote_tmp))
    monkeypatch.setenv("FAKE_REMOTE_PATH", f"{remote_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RUN_LOG", str(tmp_path / "runs.log"))
    monkeypatch.setenv("DEMO_HOSTS", json.dumps([LOCAL, PAIRED]))
    monkeypatch.setenv("DEMO_REMOTE_MIB", str(REMOTE_MIB))
    pressure = {"level": 1}
    monkeypatch.setattr(remote_compute.parallel_limit, "memory_pressure_level", lambda: pressure["level"])
    world = argparse.Namespace(
        tmp=tmp_path, repo=repo, shared=shared, remote_tmp=remote_tmp, state=state, pressure=pressure,
        monkeypatch=monkeypatch, started=tmp_path / "started", release=tmp_path / "release",
    )
    memory(world, 1024, 2)
    return world


@pytest.fixture
def real_lsof(world):
    lsof = shutil.which("lsof")
    if lsof is None:
        pytest.skip("lsof is not installed")
    world.monkeypatch.setenv("FAKE_REMOTE_PATH", f"{Path(lsof).parent}{os.pathsep}{os.defpath}")


def memory(world, available_mib, pressure):
    world.monkeypatch.setenv(remote_compute.parallel_limit.session_memory.TEST_OVERRIDE, str(available_mib))
    world.pressure["level"] = pressure


def host_plan(world, **overrides):
    channel = {
        "send": ["cp", "{archive}", f"{world.shared}/"],
        "receive": f"cp {shlex.quote(str(world.shared))}/{{name}} {{folder}}/",
    }
    return {"host": PAIRED, "available_mib": REMOTE_MIB, "cpu_count": 16, "workspace": "path:/tmp/work/demo-stage",
            "file_channel": channel, "protected_values_ready": True, **overrides}


def plan_of(world, kind="build", hosts=None):
    entries = [host_plan(world)] if hosts is None else hosts
    return {"commands": remote.checked_commands([{"command": BUILD, "kind": kind}]), "hosts": entries, "running_jobs": []}


def serve(world, plan, root=None, sources=None):
    mailbox = world.tmp / "mailbox"
    service = remote.RemoteService(mailbox, plan, root or world.repo, sources, timeout=60, watch_seconds=0.1)
    return service.start(), mailbox


def client(world, mailbox, command=BUILD, background=False, cwd=None, **extra):
    env = {**os.environ, REMOTE_MAILBOX_ENV: str(mailbox), "RUN_WHERE": "local", "STARTED": str(world.started),
           "RELEASE": str(world.release), **extra}
    argv = [sys.executable, str(CLIENT), "run", "--", *shlex.split(command)]
    if background:
        return subprocess.Popen(argv, cwd=cwd or world.repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return subprocess.run(argv, cwd=cwd or world.repo, env=env, capture_output=True, text=True, timeout=60)


def orca_calls(world):
    path = world.state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def runs(world):
    path = world.tmp / "runs.log"
    return path.read_text().splitlines() if path.exists() else []


def wait_until(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not hold in time"
        time.sleep(0.05)


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def digest(folder: Path) -> dict:
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def prompt_run(**fields):
    base = {"target": "qa", "role": "qa", "capability": None, "fallback": False, "runner": "codex",
            "model": "gpt-6.2-sol", "effort": "high", "writing": False, "add_dirs": (), "resume": None,
            "instructions": None}
    return Run(**{**base, **fields})


def test_QA와_작업자_프롬프트에만_무거운_명령_절이_들어간다(tmp_path):
    """QA와 모든 구현 작업자(implementation, worker 역할, worker 에이전트 대체 실행)의 프롬프트에는 클라이언트 절과 목록이 있고, 판단 역할 프롬프트에는 없다."""
    # given
    assignment = tmp_path / "assignment.md"
    assignment.write_text("Check the demo change.\n")
    instructions = tmp_path / "worker.md"
    instructions.write_text("Implement the assignment.\n")
    args = argparse.Namespace(assignment=str(assignment))
    plan = {"commands": remote.checked_commands([{"command": BUILD, "kind": "build"}]), "hosts": [], "running_jobs": []}
    targets = {
        "qa": prompt_run(remote_plan=plan),
        "worker": prompt_run(target="implementation", role=None, capability="implementation", writing=True,
                             instructions=instructions, remote_plan=plan),
        "worker role": prompt_run(target="worker", role="worker", writing=True, remote_plan=plan),
        "worker agent": prompt_run(target="agent", role=None, writing=True, agent="worker", body="Do the work.\n",
                                   remote_plan=plan),
        "reviewer": prompt_run(target="reviewer", role="reviewer"),
        "challenger": prompt_run(target="challenger", role="challenger"),
    }

    # when
    prompts = {name: compose(run, args, ROOT, str(tmp_path)) for name, run in targets.items()}

    # then
    for name in ("qa", "worker", "worker role", "worker agent"):
        assert "## Heavy commands" in prompts[name]
        assert f"python3 {CLIENT.as_posix()} run -- <command>" in prompts[name]
        assert f"`{BUILD}`" in prompts[name]
        assert "Aside on this local machine" in prompts[name]
        assert prompts[name].index("## Heavy commands") < prompts[name].index("## Assignment")
    for name in ("reviewer", "challenger"):
        assert "Heavy commands" not in prompts[name]


@pytest.mark.parametrize("arguments", [
    ["qa", "--author-family", "claude"],
    ["implementation", "--host", "codex", "--worker-cell", "open", "--instructions", "{instructions}", "--add-dir", "{dir}"],
    ["worker", "--add-dir", "{dir}"],
    ["agent", "--name", "worker", "--host", "codex", "--fallback", "--add-dir", "{dir}"],
])
def test_무거운_명령_목록_없이_QA나_작업자를_시작하면_종료_코드_2다(tmp_path, arguments):
    """회귀: worker 진입점으로 시작한 작업자가 목록 없이 무거운 명령을 로컬에서 돌렸다. 부모가 --remote-plan도
    --no-heavy-commands도 주지 않으면 실행기는 옵션 이름을 알리고 2로 끝난다."""
    # given
    (tmp_path / "assignment.md").write_text("Check it.\n")
    (tmp_path / "worker.md").write_text("Implement it.\n")
    argv = [part.replace("{instructions}", str(tmp_path / "worker.md")).replace("{dir}", str(tmp_path)) for part in arguments]

    # when
    completed = subprocess.run(
        [sys.executable, str(RUNNER), *argv, "--assignment", str(tmp_path / "assignment.md"),
         "--result", str(tmp_path / "result.md")],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
    )

    # then
    assert completed.returncode == 2
    assert "--remote-plan <file>" in completed.stderr
    assert json.loads(completed.stdout.splitlines()[-1])["exit"] == 2


def test_목록은_정확한_명령과_종류를_요구하고_판단_역할은_받지_않는다(tmp_path):
    """명령 종류가 빠진 목록, 판단 역할의 목록, 두 옵션을 함께 준 실행을 사용 오류로 거부한다."""
    # given
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps({"commands": [{"command": BUILD}]}))
    qa = prompt_run()
    reviewer = prompt_run(target="reviewer", role="reviewer")

    # when / then
    with pytest.raises(UsageError, match="kind of build, test, or data"):
        remote.load_plan(argparse.Namespace(remote_plan=str(plan_file), no_heavy_commands=False), qa)
    with pytest.raises(UsageError, match="only for qa and implementation worker runs"):
        remote.load_plan(argparse.Namespace(remote_plan=str(plan_file), no_heavy_commands=False), reviewer)
    with pytest.raises(UsageError, match="not both"):
        remote.load_plan(argparse.Namespace(remote_plan=str(plan_file), no_heavy_commands=True), qa)
    assert remote.load_plan(argparse.Namespace(remote_plan=None, no_heavy_commands=True), qa) is None


def test_목록에_없는_명령은_메모리가_모자라면_결정을_돌려주고_시작하지_않는다(world):
    """준비된 호스트가 있어도 목록에 없는 명령은 옮기지 않고, 메모리 부족이면 아무것도 시작하지 않는다."""
    # given
    service, mailbox = serve(world, plan_of(world))

    # when
    completed = client(world, mailbox, command="sh gradlew assemble")
    service.stop()

    # then
    decision, = service.evidence()["remote_decisions"]
    assert completed.returncode == 75
    assert "decision is needed" in completed.stdout
    assert decision["kind"] == "placement"
    assert decision["reason"] == "memory is short and the command is not one the parent listed"
    assert decision["options"][0] == {"action": "run_locally"}
    assert runs(world) == [] and not world.started.exists()
    assert orca_calls(world) == [
        ["host", "list", "--json"], ["diagnostics", "memory", "--environment", "runtime-demo", "--json"],
    ]


def test_자식_실행_계획에서_빠진_페어링_서버도_결정에_표시한다(world):
    """계획에 호스트 근거가 없더라도 메모리를 읽은 페어링 서버와 부족한 실행 근거를 이름으로 알린다."""
    # given
    memory(world, 1024, 1)
    command = "sh gradlew test"
    plan = {"commands": remote.checked_commands([{"command": command, "kind": "test"}]),
            "hosts": [], "running_jobs": []}
    service = remote.RemoteService(world.tmp / "mailbox", plan, world.repo, None)

    # when
    answer = service.place(shlex.split(command), str(world.repo), plan["commands"][0], "pending")

    # then
    assert answer["placement"] == "decision"
    row, = [row for row in answer["decision"]["blocked"] if row["host"] != "local"]
    assert row == {"host": "demo-remote",
                   "reason": "reachable with 24576 MiB available; no confirmed file channel for the inputs and saved results"}


def test_자식_실행_계획은_호스트_행_없이_ID로_명령_근거를_제공한다(world):
    """계획의 호스트 ID와 명령별 근거를 확인할 때 Orca 호스트 행을 요구하지 않는다."""
    # given
    entry = {"host_id": "runtime-demo", "work": {"sh gradlew test": {"protected_values_ready": True}}}

    # when
    hosts = remote.checked_hosts([entry])

    # then
    assert hosts == [entry]


def test_동시_테스트는_페어링_서버에서_읽은_메모리를_두_번_배정하지_않는다(world, monkeypatch):
    """페어링 서버의 24576 MiB로는 동시에 들어온 16384 MiB 테스트 중 하나만 실행할 수 있다."""
    # given
    memory(world, 1024, 1)
    monkeypatch.setattr(remote_compute.parallel_limit, "run_memory_mib", lambda _: 16384)
    plan = {
        **plan_of(world, hosts=[host_plan(world, available_mib=65536)]),
        "commands": remote.checked_commands([
            {"command": "sh gradlew test", "kind": "test"},
            {"command": "sh gradlew integrationTest", "kind": "test"},
        ]),
    }
    service = remote.RemoteService(world.tmp / "mailbox", plan, world.repo, None)
    first, second = plan["commands"]

    # when
    with service.placement(first["tokens"], str(world.repo), first, "pending") as first_answer:
        with service.placement(second["tokens"], str(world.repo), second, "pending") as second_answer:
            pass

    # then
    assert first_answer["selection"]["placement"] == "demo-remote"
    assert second_answer["placement"] == "decision"
    row, = [row for row in second_answer["decision"]["blocked"] if row["host"] == "demo-remote"]
    assert row["reason"] == "reachable with 24576 MiB available; 8192 MiB remains, below the 16384 MiB estimate"
    assert "remote_moves" not in service.evidence()


def test_목록에_없는_명령은_메모리가_넉넉하면_로컬_샌드박스에서_실행한다(world):
    """정상 압박과 충분한 메모리에서 목록에 없는 명령은 클라이언트가 지금 폴더에서 직접 실행한다."""
    # given
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))

    # when
    completed = client(world, mailbox, command="sh gradlew assemble")
    service.stop()

    # then
    assert completed.returncode == 0
    assert runs(world) == [str(world.repo)]
    assert orca_calls(world) == []


def test_사본에는_수정한_파일과_새_파일이_들어가고_보호_값과_링크는_빠지며_원본은_그대로다(world):
    """추적 파일의 수정 내용과 추적 안 된 새 파일을 담고 .env와 심볼릭 링크는 빼며, 원본 저장소는 바이트 단위로 같다."""
    # given
    (world.repo / "src" / "link.kt").symlink_to(world.repo / "src" / "A.kt")
    before = digest(world.repo)
    archive = world.tmp / "snapshot.tar.gz"

    # when
    names, _ = listed_sources(world.repo)
    remote_compute.archive_inputs(world.repo, names, archive)

    # then
    with tarfile.open(archive) as bundle:
        contents = {member.name: bundle.extractfile(member).read().decode() for member in bundle.getmembers()}
    assert contents["src/A.kt"] == "edited A\n"
    assert contents["src/B.kt"] == "new B\n"
    assert ".env" not in contents and "src/link.kt" not in contents
    assert digest(world.repo) == before


def test_메모리가_모자라면_목록의_빌드를_원격_임시_폴더에서_실행하고_정리한다(world):
    """로컬 메모리가 부족하면 Base64 스크립트를 512바이트 이하의 줄로 나눠 보내고, 빌드 뒤 폴더를 지우고 터미널을 닫는다."""
    # given
    before = digest(world.repo)
    placement = host_plan(world)
    host_evidence = {"host_id": "runtime-demo", "work": {BUILD: {
        key: placement[key] for key in ("workspace", "file_channel", "protected_values_ready")
    }}}
    service, mailbox = serve(world, plan_of(world, hosts=remote.checked_hosts([host_evidence])))

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    move, = service.evidence()["remote_moves"]
    calls = orca_calls(world)
    sends = [call for call in calls if call[:2] == ["terminal", "send"]]
    assert all(call[2:5] == ["--terminal", "term_demo-remote", "--text"] and call[6] == "--enter" for call in sends)
    first, *continuations, execute = [call[5] for call in sends]
    assert all(len(call[5].encode("utf-8")) <= 512 for call in sends)
    assert execute == 'printf %s "$rr_b" | base64 -d | /bin/sh; unset rr_b'
    first_chunk = re.fullmatch(r"rr_b=([A-Za-z0-9+/]+)", first)
    later_chunks = [re.fullmatch(r"rr_b=\$\{rr_b\}([A-Za-z0-9+/]+={0,2})", line) for line in continuations]
    assert first_chunk is not None and all(later_chunks)
    encoded = first_chunk[1] + "".join(chunk[1] for chunk in later_chunks)
    assert len(encoded) > 1024
    archive, = world.shared.glob("role-runner-*.tar.gz")
    nonce = archive.name.removeprefix("role-runner-").removesuffix(".tar.gz")
    assert base64.b64decode(encoded, validate=True).decode() == remote_script(
        placement["file_channel"], archive.name, ".", BUILD, nonce,
    )
    assert completed.returncode == 0, completed.stderr
    assert "A=edited A" in completed.stdout and "B=new B" in completed.stdout
    assert "ENV-LEAK" not in completed.stdout and "build-done" in completed.stdout
    assert "ran on demo-remote" in completed.stderr
    assert not world.started.exists()
    assert runs(world)[0].startswith(str(world.remote_tmp.resolve())) or runs(world)[0].startswith(str(world.remote_tmp))
    assert (move["command"], move["kind"], move["host"], move["exit"]) == (BUILD, "build", "demo-remote", 0)
    assert move["cleanup"] == "removed" and move["terminal"] == "closed"
    assert list(world.remote_tmp.iterdir()) == []
    assert ["terminal", "close", "--terminal", "term_demo-remote", "--environment", "demo-remote", "--json"] in calls
    assert digest(world.repo) == before


def test_정리_셸만_사용하는_원격_폴더는_열린_파일이_없으면_지운다(world, real_lsof):
    """압축을 푼 파일을 아무도 열고 있지 않고 정리 셸만 폴더를 사용하면 폴더를 지운다."""
    # given
    stop = threading.Event()

    # when
    outcome = remote.run_on_host(host_plan(world), "cat src/A.kt", ".", world.repo, None, time.monotonic() + 5, stop)

    # then
    assert outcome["exit"] == 0
    assert outcome["output"] == "edited A"
    assert outcome["cleanup"] == "removed"
    assert not Path(outcome["folder"]).exists()


def test_다른_프로세스가_작업_중인_원격_폴더는_남겨_둔다(world, real_lsof):
    """다른 프로세스가 원격 폴더를 작업 디렉터리로 사용하면 폴더를 남기고 이유를 알린다."""
    # given
    pid_file = world.tmp / "holder.pid"
    command = f'{{ sleep 30 </dev/null >/dev/null 2>&1 & echo "$!" > {shlex.quote(str(pid_file))}; }}'
    stop = threading.Event()

    # when
    try:
        outcome = remote.run_on_host(host_plan(world), command, ".", world.repo, None, time.monotonic() + 5, stop)
    finally:
        if pid_file.exists():
            with suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGTERM)

    # then
    assert outcome["exit"] == 0
    assert outcome["cleanup"] == {"kept": outcome["folder"], "reason": "a process still uses it"}
    assert Path(outcome["folder"]).is_dir()


def test_zsh_히스토리_확장이_켜져도_원격_명령을_실행하고_폴더를_지운다(world, monkeypatch, real_lsof):
    """히스토리 확장이 켜진 대화형 zsh에 명령을 여러 줄로 보내도 사본을 빌드하고 시작, 종료, 정리 표식을 출력하며 임시 폴더를 지운다."""
    # given
    zsh = shutil.which("zsh")
    if zsh is None:
        pytest.skip("interactive zsh is not installed")
    monkeypatch.setenv("FAKE_REMOTE_ZSH", zsh)
    stop = threading.Event()

    # when
    outcome = remote.run_on_host(host_plan(world), BUILD, ".", world.repo, None, time.monotonic() + 5, stop)

    # then
    archive, = world.shared.glob("role-runner-*.tar.gz")
    nonce = archive.name.removeprefix("role-runner-").removesuffix(".tar.gz")
    lines = json.loads((world.state / "output.json").read_text())
    assert f"__RR_{nonce}_START__" in lines, lines
    assert f"__RR_{nonce}_EXIT__ 0" in lines
    assert f"__RR_{nonce}_CLEANUP__ removed" in lines
    assert "A=edited A" in lines and "build-done" in lines
    assert outcome["cleanup"] == "removed"
    assert list(world.remote_tmp.iterdir()) == []


def test_QA_원격_압축은_원본_목록을_쓰고_하드_링크를_보내지_않는다(world, monkeypatch):
    """사본을 만든 뒤 생긴 파일과 .env의 하드 링크는 전송하지 않고 건너뛴 링크를 상태에 기록한다."""
    # given
    (world.repo / "src" / "settings.txt").hardlink_to(world.repo / ".env")
    seen = {}

    def child(marker, command, prompt, cwd, timeout, scratch=None, on_line=None, extra_env=None):
        copy = scratch / "repo"
        (copy / "src" / "generated.kt").write_text("generated later\n")
        (copy / "src" / "A.kt").write_text("edited in scratch\n")
        seen["copy_has_alias"] = (copy / "src" / "settings.txt").exists()
        seen["completed"] = client(world, Path(extra_env[REMOTE_MAILBOX_ENV]), cwd=copy)
        return "{}"

    monkeypatch.setattr(role_runner, "run_child", child)
    monkeypatch.setattr(role_runner, "claude_outcome", lambda *args: ({"result": "ok"}, {}))
    run = prompt_run(runner="claude", model="claude-opus-5-5", remote_plan=plan_of(world))
    args = argparse.Namespace(timeout=60, result=str(world.tmp / "result.md"))

    # when
    _, evidence = role_runner.run_claude(args, run, "prompt", str(world.repo))

    # then
    assert seen["completed"].returncode == 0, seen["completed"].stderr
    assert "A=edited in scratch" in seen["completed"].stdout
    assert not seen["copy_has_alias"]
    assert evidence["remote_moves"][0]["skipped_hard_links"] == ["src/settings.txt"]
    with tarfile.open(next(world.shared.glob("*.tar.gz"))) as bundle:
        assert {"src/settings.txt", "src/generated.kt", ".env"}.isdisjoint(bundle.getnames())


@pytest.mark.parametrize(("variable", "value", "reason"), [
    ("FAKE_LSOF_PID", "4242", "a process still uses it"),
    ("FAKE_LSOF_EXIT", "2", "lsof exited 2"),
    ("FAKE_LSOF_WARNING", "1", "lsof gave an uncertain result"),
])
def test_폴더_사용자가_없다고_확인하지_못하면_원격_폴더를_남기고_이유를_알린다(world, variable, value, reason):
    """폴더를 쓰는 프로세스가 있거나 확인에 실패하면 폴더를 남기고 결과와 증거에 이유를 적는다."""
    # given
    world.monkeypatch.setenv(variable, value)
    service, mailbox = serve(world, plan_of(world))

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    move, = service.evidence()["remote_moves"]
    kept, = world.remote_tmp.iterdir()
    assert completed.returncode == 0
    assert move["cleanup"] == {"kept": move["folder"], "reason": reason}
    assert Path(move["folder"]).resolve() == kept.resolve()
    assert f"kept the temporary folder {move['folder']}" in completed.stderr
    assert reason in completed.stderr
    assert move["terminal"] == "closed"


@pytest.mark.parametrize(("hosts", "kind", "options"), [
    ("full", "placement", [{"action": "run_locally"}, {"action": "skip"}]),
    ("push", "approval", [{"action": "approve"}, {"action": "decline"}]),
])
def test_옮길_곳이_없거나_push가_필요하면_결정만_돌려주고_원격_명령을_보내지_않는다(world, hosts, kind, options):
    """메모리가 모자라거나 push 승인이 필요하면 호스트 조회 후 결정을 남기고 터미널을 열거나 파일을 보내지 않는다."""
    # given
    if hosts == "full":
        world.monkeypatch.setenv("DEMO_REMOTE_MIB", "1024")
    entry = host_plan(world) if hosts == "full" else host_plan(world, commit="push")
    service, mailbox = serve(world, plan_of(world, hosts=[entry]))

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    decision, = service.evidence()["remote_decisions"]
    assert completed.returncode == 75
    assert decision["kind"] == kind and decision["options"] == options
    assert orca_calls(world) == [
        ["host", "list", "--json"], ["diagnostics", "memory", "--environment", "runtime-demo", "--json"],
    ]
    assert list(world.shared.iterdir()) == []
    assert runs(world) == []


def test_사용자가_로컬_실행을_고르면_다시_시작한_실행은_메모리가_모자라도_로컬에서_빌드한다(world):
    """부모가 결정에 대한 답으로 그 명령에 placement local을 주면, 같은 저메모리에서도 결정 없이 로컬에서 실행한다."""
    # given
    plan = {**plan_of(world, hosts=[]),
            "commands": remote.checked_commands([{"command": BUILD, "kind": "build", "placement": "local"}])}
    service, mailbox = serve(world, plan)

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    assert completed.returncode == 0 and "build-done" in completed.stdout
    assert runs(world) == [str(world.repo)]
    assert service.evidence() == {} and orca_calls(world) == []


def test_부모가_건너뛰기를_지정하면_명령을_시작하지_않고_선택을_알린다(world):
    """placement가 skip이면 메모리가 충분해도 어느 호스트에서도 실행하지 않고 skipped 결정으로 75를 반환한다."""
    # given
    memory(world, 8192, 1)
    plan = {**plan_of(world),
            "commands": remote.checked_commands([{"command": BUILD, "kind": "build", "placement": "skip"}])}
    service, mailbox = serve(world, plan)

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    assert completed.returncode == 75
    assert "the parent skipped this command" in completed.stdout
    assert "decision is needed" not in completed.stdout
    assert service.evidence() == {"remote_decisions": [{"name": BUILD, "kind": "skipped"}]}
    assert runs(world) == [] and orca_calls(world) == []


def test_동시_요청은_이미_예약한_호스트_메모리를_다시_선택하지_않는다(world, monkeypatch):
    """빌드 하나가 들어갈 호스트에 첫 요청이 자리를 잡으면 동시에 들어온 다음 요청은 배치 결정을 돌려준다."""
    # given
    monkeypatch.setenv("DEMO_REMOTE_MIB", "1536")
    service, mailbox = serve(world, plan_of(world))
    first_selected = threading.Event()
    release = threading.Event()
    carry_out = service.carry_out

    def hold_remote(answer, *args):
        if answer["placement"] == "remote" and not first_selected.is_set():
            first_selected.set()
            assert release.wait(15)
        return carry_out(answer, *args)

    monkeypatch.setattr(service, "carry_out", hold_remote)
    requests = mailbox / "requests"
    request = {"command": shlex.split(BUILD), "cwd": str(world.repo)}
    remote.write_json(requests / "first.json", request)
    assert first_selected.wait(10)

    # when
    try:
        remote.write_json(requests / "second.json", request)
        second = mailbox / "replies" / "second.json"
        wait_until(second.exists)
        second_reply = remote.read_json(second)
        release.set()
        wait_until((mailbox / "replies" / "first.json").exists)
    finally:
        release.set()
        service.stop()

    # then
    assert second_reply["placement"] == "decision"
    move, = service.evidence()["remote_moves"]
    assert move["host"] == "demo-remote"
    assert len(runs(world)) == 1


@pytest.mark.parametrize("acknowledge", [True, False])
def test_정상_종료나_중지_응답_시간_초과_뒤에는_원격에서_다시_실행하지_않는다(world, monkeypatch, acknowledge):
    """중지 요청에 정상 종료가 기록되면 로컬 코드를 돌려주고, 응답 시한을 넘기면 결정을 돌려준다."""
    # given
    monkeypatch.setattr(remote, "STOP_ACK_SECONDS", 0.3)
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))
    remote.write_json(mailbox / "requests" / "demo.json", {"command": shlex.split(BUILD), "cwd": str(world.repo)})
    wait_until((mailbox / "replies" / "demo.json").exists)
    write_json = remote.write_json

    def put_local_exit(path, value):
        write_json(path, value)
        if acknowledge and path.parent.name == "control":
            write_json(mailbox / "state" / "demo.ended.json", {"exit": 7, "stopped": False, "outside_signal": False})

    monkeypatch.setattr(remote, "write_json", put_local_exit)

    # when
    world.pressure["level"] = remote_compute.parallel_limit.PRESSURE_WARNING
    final = mailbox / "replies" / "demo.final.json"
    wait_until(final.exists)
    reply = remote.read_json(final)
    service.stop()

    # then
    assert all(call[0] != "terminal" for call in orca_calls(world))
    assert "remote_moves" not in service.evidence()
    if acknowledge:
        assert reply == {"placement": "local_result", "exit": 7}
    else:
        assert reply["placement"] == "decision"
        assert reply["decision"]["kind"] == "local_stop_unconfirmed"
        assert reply["decision"]["reason"] == "the local stop acknowledgement timed out"


@pytest.mark.parametrize("hosts", ["ready", "none"])
def test_밖에서_죽인_로컬_명령은_로컬에서_다시_시작하지_않는다(world, hosts):
    """실행 밖의 신호로 끝난 빌드는 준비된 호스트에서 다시 돌리고, 호스트가 없으면 끝나지 못한 이유를 결정으로 돌려준다."""
    # given
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world, hosts=None if hosts == "ready" else []))

    # when
    completed = client(world, mailbox, KILL_LOCAL="1")
    service.stop()

    # then
    local_runs = [line for line in runs(world) if line == str(world.repo)]
    assert local_runs == [str(world.repo)]
    assert "a signal from outside this run ended the command" in completed.stderr
    if hosts == "ready":
        move, = service.evidence()["remote_moves"]
        assert completed.returncode == 0 and "build-done" in completed.stdout
        assert move["reason"] == "killed by a signal outside the run"
    else:
        decision, = service.evidence()["remote_decisions"]
        assert completed.returncode == 75
        assert decision["kind"] == "not_finished"
        assert "cannot restart locally" in decision["line"]
        assert "reachable with 24576 MiB available" in decision["line"]
        assert all(call[0] != "terminal" for call in orca_calls(world))


def test_로컬_빌드_중_압박이_경고로_오르면_멈추고_원격에서_처음부터_다시_실행한다(world):
    """8 GiB와 정상 압박에서 시작한 빌드는 압박이 경고가 되면 프로세스 그룹을 멈추고 demo-remote에서 다시 실행한다."""
    # given
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))
    process = client(world, mailbox, background=True, HOLD_LOCAL="1")
    wait_until(world.started.exists)

    # when
    world.pressure["level"] = remote_compute.parallel_limit.PRESSURE_WARNING
    stdout, stderr = process.communicate(timeout=60)
    service.stop()

    # then
    move, = service.evidence()["remote_moves"]
    assert process.returncode == 0, stderr
    assert "memory ran short" in stderr and "build-done" in stdout
    assert move["reason"] == "local memory pressure while it ran locally"
    assert move["host"] == "demo-remote" and move["cleanup"] == "removed"
    assert runs(world)[0] == str(world.repo) and len(runs(world)) == 2


def test_SIGTERM을_무시한_그룹_구성원을_종료한_뒤_원격_실행을_시작한다(world, monkeypatch):
    """그룹 리더가 먼저 사라져도 SIGTERM을 무시한 구성원이 없어질 때까지 원격 실행을 시작하지 않는다."""
    # given
    local = world.repo / "hold.py"
    local.write_text(
        "import os, time\n"
        "from pathlib import Path\n"
        "Path(os.environ['STARTED']).write_text(str(os.getpgrp()))\n"
        "time.sleep(60)\n"
    )
    (world.repo / "gradlew").write_text(
        f'if [ "$RUN_WHERE" = local ]; then exec {shlex.quote(sys.executable)} hold.py; fi\necho remote-done\n'
    )
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))
    process = client(world, mailbox, background=True)
    wait_until(lambda: world.started.exists() and world.started.stat().st_size > 0)
    pgid = int(world.started.read_text())
    resistant = subprocess.Popen(
        [sys.executable, "-c",
         "import signal, sys, time; from pathlib import Path; "
         "signal.signal(signal.SIGTERM, signal.SIG_IGN); Path(sys.argv[1]).touch(); time.sleep(60)",
         str(world.release)],
        process_group=pgid,
    )
    reaper = threading.Thread(target=resistant.wait)
    reaper.start()
    wait_until(world.release.exists)
    remote_started_after_stop = []
    run_on_host = remote.run_on_host

    def watch_remote(*args):
        remote_started_after_stop.append(group_gone(pgid))
        return run_on_host(*args)

    monkeypatch.setattr(remote, "run_on_host", watch_remote)

    # when
    try:
        world.pressure["level"] = remote_compute.parallel_limit.PRESSURE_WARNING
        stdout, stderr = process.communicate(timeout=30)
    finally:
        if not group_gone(pgid):
            os.killpg(pgid, signal.SIGKILL)
        reaper.join(5)
        service.stop()

    # then
    assert process.returncode == 0, stderr + stdout
    assert resistant.returncode == -signal.SIGKILL
    assert remote_started_after_stop == [True]
    assert "remote-done" in stdout


@pytest.mark.parametrize("separate_session", [False, True])
def test_실행기가_시간_초과로_자식을_끝내면_로컬_명령_그룹도_사라진다(world, separate_session):
    """시간 초과로 자식을 종료하면 다른 세션의 클라이언트가 시작한 로컬 작업도 함께 종료된다."""
    # given
    (world.repo / "gradlew").write_text(
        f'exec {shlex.quote(sys.executable)} -c \'import os,time; '
        'open(os.environ["STARTED"], "w").write(str(os.getpgrp())); time.sleep(60)\'\n'
    )
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))
    command = [sys.executable, str(CLIENT), "run", "--", *shlex.split(BUILD)]
    if separate_session:
        command = [sys.executable, "-c",
                   "import subprocess, sys; subprocess.run(sys.argv[1:], start_new_session=True)", *command]
    env = {REMOTE_MAILBOX_ENV: str(mailbox), "STARTED": str(world.started)}

    # when
    try:
        with pytest.raises(RunnerError, match="exceeded the 2 second timeout"):
            run_child("qa", command, "", str(world.repo), 2, extra_env=env)
    finally:
        service.stop()

    # then
    assert group_gone(int(world.started.read_text()))
    assert "remote_moves" not in service.evidence()


def test_데이터_작업은_압박이_올라도_계속_돌고_멈출지_결정을_남긴다(world):
    """데이터 작업은 같은 압박에서 멈추지 않고, 멈추고 옮길지 계속 돌릴지의 결정을 상태 증거에 남긴다."""
    # given
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world, kind="data"))
    process = client(world, mailbox, background=True, HOLD_LOCAL="1")
    wait_until(world.started.exists)

    # when
    world.pressure["level"] = remote_compute.parallel_limit.PRESSURE_WARNING
    wait_until(lambda: "remote_decisions" in service.evidence())
    world.release.touch()
    stdout, _ = process.communicate(timeout=60)
    service.stop()

    # then
    decision, = service.evidence()["remote_decisions"]
    assert process.returncode == 0 and "build-done" in stdout
    assert decision["kind"] == "stop_running"
    assert decision["options"] == [{"action": "stop_and_move"}, {"action": "keep_running"}]
    assert "remote_moves" not in service.evidence()
    assert runs(world) == [str(world.repo)]
    assert all(call[0] != "terminal" for call in orca_calls(world))


def test_정상_압박과_넉넉한_메모리에서는_목록의_빌드도_로컬에서_실행한다(world):
    """8 GiB와 정상 압박이 계속되면 빌드는 옮기지 않고 지금 폴더에서 실행한다."""
    # given
    memory(world, 8192, 1)
    service, mailbox = serve(world, plan_of(world))

    # when
    completed = client(world, mailbox)
    service.stop()

    # then
    assert completed.returncode == 0 and "build-done" in completed.stdout
    assert runs(world) == [str(world.repo)]
    assert orca_calls(world) == [] and service.evidence() == {}


def test_QA_실행은_scratch_안의_우편함을_자식에게_알리고_사본을_원격_사본_뿌리로_쓴다(world, monkeypatch):
    """QA 실행은 scratch 폴더 안에 우편함을 두고 그 경로를 자식 환경으로 넘기며, 자식이 끝나면 도우미를 멈춘다."""
    # given
    seen = {}

    def child(marker, command, prompt, cwd, timeout, scratch=None, on_line=None, extra_env=None):
        seen.update(mailbox=Path(extra_env[REMOTE_MAILBOX_ENV]), scratch=scratch,
                    folders=sorted(path.name for path in Path(extra_env[REMOTE_MAILBOX_ENV]).iterdir()))
        return "{}"

    monkeypatch.setattr(role_runner, "run_child", child)
    monkeypatch.setattr(role_runner, "claude_outcome", lambda *args: ({"result": "ok"}, {"session": "demo"}))
    run = prompt_run(runner="claude", model="claude-opus-5-5", remote_plan=plan_of(world))
    args = argparse.Namespace(timeout=60, result=str(world.tmp / "result.md"))

    # when
    result, evidence = role_runner.run_claude(args, run, "prompt", str(world.repo))

    # then
    assert seen["mailbox"] == seen["scratch"] / "remote"
    assert seen["folders"] == sorted(remote.MAILBOX_FOLDERS)
    assert evidence == {"session": "demo"}
    assert not seen["scratch"].exists()


def test_작업자_실행의_우편함은_Claude_샌드박스_쓰기_목록과_Codex_쓰기_폴더에_들어간다(tmp_path):
    """Claude 작업자에는 우편함을 쓰기 목록에 더하는 설정을, Codex 작업자에는 우편함을 쓰기 가능한 폴더로 넘긴다."""
    # given
    mailbox = tmp_path / "role-runner-remote-demo"
    worker = prompt_run(target="implementation", role=None, capability="implementation", writing=True,
                        runner="claude", model="claude-opus-5-5", add_dirs=(str(tmp_path / "work"),),
                        instructions=tmp_path / "worker.md")
    codex = prompt_run(target="implementation", role=None, capability="implementation", writing=True,
                       add_dirs=(str(tmp_path / "work"), mailbox.as_posix()), instructions=tmp_path / "worker.md")

    # when
    claude_argv = role_runner.claude_command(worker, mailbox=mailbox)
    codex_argv = role_runner.codex_command(codex, str(tmp_path), str(tmp_path / "result.md"), [])

    # then
    settings = json.loads(claude_argv[claude_argv.index("--settings") + 1])
    assert settings == {"sandbox": {"filesystem": {"allowWrite": [mailbox.as_posix()]}}}
    assert "--settings" not in role_runner.claude_command(worker)
    assert codex_argv[codex_argv.index(mailbox.as_posix()) - 1] == "--add-dir"
