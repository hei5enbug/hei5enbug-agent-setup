"""가짜 호스트와 메모리 수치로 작업을 옮길 조건과 Orca 명령 경로를 확인한다."""

import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "remote_compute.py"
sys.path.insert(0, str(SCRIPT.parent))

import remote_compute as rc  # noqa: E402

LOCAL = {"kind": "local", "id": "local", "name": "demo-local", "selector": "--host local"}
PAIRED = {
    "kind": "environment",
    "id": "runtime-demo",
    "name": "demo-remote",
    "selector": "--environment demo-remote",
}
SSH = {"kind": "ssh", "id": "demo-id", "name": "demo-ssh", "selector": "--host ssh:demo-id"}
BUILD = "Gradle build"


@pytest.fixture
def build(tmp_path):
    path = tmp_path / "demo-app"
    path.mkdir()
    (path / "build.gradle.kts").touch()
    return {"name": BUILD, "kind": "build", "cwd": str(path), "repository": True, "extra_files": []}


def local(mib=1024, pressure=1):
    return {"available_mib": mib, "cpu_count": 8, "pressure": pressure}


def reading(work=None, mib=24 * 1024, cpus=16):
    return {"available_mib": mib, "cpu_count": cpus, "work": work if work is not None else {
        BUILD: {"commit": "fetchable", "preparation": ["Fetch the commit and create a child worktree."]},
    }}


@pytest.mark.parametrize(("memory", "pressure", "shortfall"), [
    pytest.param(1024, 1, 512, id="가용 메모리가 실행 추정치보다 적으면 배치를 묻는다"),
    pytest.param(8192, 2, 0, id="가용 메모리가 충분해도 경고 상태면 배치를 묻는다"),
    pytest.param(8192, 4, 0, id="메모리 압력이 심각하면 배치를 묻는다"),
])
def test_메모리가_부족하면_원격과_로컬을_같은_질문에_제시한다(build, memory, pressure, shortfall):
    # given
    plan = rc.check({"work": [build]}, local(memory, pressure))

    # when
    result = rc.offer(plan, [LOCAL, PAIRED], {"runtime-demo": reading()})

    # then
    assert plan["probe_hosts"]
    question = result["question"]
    assert question["keep_local"]
    assert question["local"] == {
        "available_mib": memory, "cpu_count": 8, "pressure": pressure,
        "estimated_peak_mib": 1536, "shortfall_mib": shortfall,
    }
    assert len(question["remote"]) == 1
    remote = question["remote"][0]
    assert remote["host"]["name"] == "demo-remote"
    assert (remote["available_mib"], remote["cpu_count"]) == (24576, 16)
    assert [work["name"] for work in remote["commands"]] == [BUILD]
    assert remote["commands"][0]["preparation"] == ["Fetch the commit and create a child worktree."]
    assert remote["agent_sessions"] == []
    assert question["parallel"] is None


def test_새_에이전트_세션과_세_실행의_병렬_한도를_한번에_묻는다(build):
    # given
    agent = {**build, "name": "demo worker", "kind": "agent"}
    tests = {**build, "name": "demo tests", "kind": "test"}
    plan = rc.check({"work": [build, agent, tests]}, local())
    parallel = {"recommendation": 1, "reason": "1024 MiB available", "planned_peak": 3}
    evidence = {name: {"commit": "fetchable"} for name in (BUILD, "demo worker", "demo tests")}

    # when
    result = rc.offer(plan, [PAIRED], {"runtime-demo": reading(evidence)}, parallel)

    # then
    question = result["question"]
    assert question["parallel"] == parallel
    assert question["local"]["estimated_peak_mib"] == 4608
    remote = question["remote"][0]
    assert [work["name"] for work in remote["commands"]] == [BUILD, "demo tests"]
    assert [work["name"] for work in remote["agent_sessions"]] == ["demo worker"]


@pytest.mark.parametrize(("asked", "expected"), [
    pytest.param(False, True, id="호스트 목록 응답에서 배치와 병렬 선택을 한 질문으로 만든다"),
    pytest.param(True, False, id="같은 요청에서 이미 물었으면 두 선택을 모두 다시 묻지 않는다"),
])
def test_명령줄에서_같은_요청의_질문_상태를_반영한다(build, asked, expected, monkeypatch, capsys):
    # given
    data = {
        "check": rc.check({"work": [build], "asked": asked}, local()),
        "host_list": {"ok": True, "result": {"hosts": [LOCAL, PAIRED]}},
        "readings": {"runtime-demo": reading()},
        "parallel": {"recommendation": 1, "reason": "1024 MiB available", "planned_peak": 3},
    }
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "offer"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))

    # when
    code = rc.main()

    # then
    assert code == 0
    question = json.loads(capsys.readouterr().out)["question"]
    assert bool(question) is expected
    if expected:
        assert question["remote"][0]["host"]["name"] == "demo-remote"
        assert question["parallel"]["recommendation"] == 1


@pytest.mark.parametrize(("request_state", "memory"), [
    pytest.param({}, 8192, id="메모리가 충분하면 원격을 묻지 않는다"),
    pytest.param({}, 1536, id="가용 메모리가 실행 추정치와 같으면 원격을 묻지 않는다"),
    pytest.param({"placement": "local"}, 1024, id="로컬에서 실행하라는 요청이 있으면 원격을 묻지 않는다"),
    pytest.param({"placement": "demo-remote"}, 1024, id="원격 호스트를 지정했으면 다시 묻지 않는다"),
    pytest.param({"asked": True}, 1024, id="같은 요청에서 이미 물었으면 다시 묻지 않는다"),
    pytest.param({"heavy_started": True}, 1024, id="무거운 작업을 시작했으면 실행 위치를 묻지 않는다"),
])
def test_다시_확인할_필요가_없으면_호스트를_조회하지_않는다(build, request_state, memory):
    # given
    request = {"work": [build], **request_state}

    # when
    plan = rc.check(request, local(memory))

    # then
    assert not plan["probe_hosts"]


def test_CPU_부하가_높아도_메모리가_충분하면_로컬에_둔다(build, monkeypatch, capsys):
    # given
    monkeypatch.setenv("HEI5ENBUG_MACHINE_COUNTERS_FOR_TESTS", "40,8,0.5,0.5")
    monkeypatch.setenv(rc.parallel_limit.session_memory.TEST_OVERRIDE, "8192")
    monkeypatch.setattr(rc.parallel_limit, "memory_pressure_level", lambda: 1)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "check"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"work": [build]})))

    # when
    code = rc.main()

    # then
    assert code == 0
    assert json.loads(capsys.readouterr().out)["probe_hosts"] is False


@pytest.mark.parametrize("readings", [
    pytest.param({}, id="메모리 응답이 없는 호스트는 제안하지 않는다"),
    pytest.param({"runtime-demo": reading(mib=1024, cpus=64)}, id="CPU가 많아도 가용 메모리가 같으면 제안하지 않는다"),
])
def test_메모리_여유가_더_큰_호스트가_없으면_원격을_묻지_않는다(build, readings):
    # given
    plan = rc.check({"work": [build]}, local())

    # when
    result = rc.offer(plan, [LOCAL, PAIRED], readings)

    # then
    assert result == {"question": None, "blocked": []}


def test_파일을_보낼_경로가_없으면_로컬에_남는_이유를_돌려준다(build):
    # given
    build["extra_files"] = ["data/demo-input.csv"]
    plan = rc.check({"work": [build]}, local())

    # when
    result = rc.offer(plan, [PAIRED], {"runtime-demo": reading()})

    # then
    assert result == {"question": None, "blocked": [
        {"host": "demo-remote", "name": BUILD, "reason": "no confirmed file channel for data/demo-input.csv"},
    ]}


def test_필요한_보호_값이_원격에_없으면_파일을_보낼_수_있어도_원격을_제안하지_않는다(build):
    """이미 보호 값이 있는 호스트만 제안하고 파일 전송 경로로 보호 값을 옮기지 않는다."""
    # given
    plan = rc.check({"work": [build]}, local())
    evidence = {BUILD: {"commit": "fetchable", "file_channel": "SFTP", "blocker": "required credential unavailable"}}
    guidance = " ".join((ROOT / "instructions" / "remote-compute.md").read_text(encoding="utf-8").split())

    # when
    result = rc.offer(plan, [PAIRED], {"runtime-demo": reading(evidence)})

    # then
    assert result == {"question": None, "blocked": [
        {"host": "demo-remote", "name": BUILD, "reason": "required credential unavailable"},
    ]}
    assert "If a required protected value is unavailable there, set a `blocker`" in guidance
    assert "copy only the required unprotected files" in guidance
    assert "Transfer the required unprotected inputs Git did not deliver" in guidance


def test_복사_경로가_확인된_일반_폴더의_데이터_작업을_원격에_제안한다(tmp_path):
    # given
    folder = tmp_path / "demo-data"
    folder.mkdir()
    (folder / "demo-input.csv").touch()
    data_job = {"name": "demo analysis", "kind": "data", "cwd": str(folder), "repository": False}
    plan = rc.check({"work": [data_job]}, local(256))
    evidence = {"demo analysis": {
        "file_channel": "SFTP",
        "preparation": ["Create a temporary directory and copy the data folder with SFTP."],
    }}

    # when
    result = rc.offer(plan, [PAIRED], {"runtime-demo": reading(evidence)})

    # then
    command, = result["question"]["remote"][0]["commands"]
    assert command["estimated_mib"] == 512
    assert command["file_channel"] == "SFTP"
    assert command["preparation"] == ["Create a temporary directory and copy the data folder with SFTP."]
    assert not command["push_requires_approval"]


def test_호스트는_CPU와_무관하게_메모리가_많은_순서로_로컬에_남는_이유와_함께_제시한다(build):
    # given
    agent = {**build, "name": "demo worker", "kind": "agent", "extra_files": ["demo-input"]}
    plan = rc.check({"work": [build, agent]}, local())
    readings = {"runtime-demo": reading(mib=8192, cpus=32), "demo-id": reading(mib=16384, cpus=4)}
    for snapshot in readings.values():
        snapshot["work"]["demo worker"] = {"commit": "fetchable"}

    # when
    result = rc.offer(plan, [PAIRED, SSH], readings)

    # then
    ssh, paired = result["question"]["remote"]
    assert [item["host"]["name"] for item in (ssh, paired)] == ["demo-ssh", "demo-remote"]
    assert ssh["host"]["selector"] == "--host ssh:demo-id"
    assert ssh["blocked"] == [{"name": "demo worker", "reason": "no confirmed file channel for demo-input"}]


def test_런타임_파일을_옮겨야_하는_빌드에_별도_푸시_승인이_필요하다고_표시한다(build):
    # given
    build["extra_files"] = [".tool-versions"]
    plan = rc.check({"work": [build]}, local())
    evidence = {BUILD: {
        "commit": "push",
        "file_channel": "SFTP",
        "preparation": ["Copy .tool-versions and install the missing runtime."],
    }}

    # when
    result = rc.offer(plan, [PAIRED], {"runtime-demo": reading(evidence)})

    # then
    command, = result["question"]["remote"][0]["commands"]
    assert command["push_requires_approval"]
    assert command["preparation"] == ["Copy .tool-versions and install the missing runtime."]


@pytest.mark.parametrize(("host", "command", "selector"), [
    pytest.param(SSH, ["project", "setups"], ["--host", "ssh:demo-id", "--environment", "local"],
                 id="SSH 프로젝트 준비 상태는 호스트 선택자로 조회한다"),
    pytest.param(SSH, ["worktree", "create", "--project", "demo"],
                 ["--host", "ssh:demo-id", "--environment", "local"], id="SSH 작업 트리는 호스트 선택자로 만든다"),
    pytest.param(SSH, ["worktree", "ps", "--limit", "50"], ["--environment", "local"],
                 id="SSH 작업 트리를 찾을 때는 작업 트리 선택자 없이 제어 런타임을 조회한다"),
    pytest.param(SSH, ["terminal", "create", "--worktree", "id:demo-worktree"], ["--environment", "local"],
                 id="SSH 터미널은 원격 작업 트리를 지정해 만든다"),
    pytest.param(SSH, ["terminal", "read", "--terminal", "term_demo-a"], ["--environment", "local"],
                 id="SSH 터미널은 반환된 핸들로 읽는다"),
    pytest.param(SSH, ["terminal", "send", "--terminal", "term_demo-a", "--text", "pwd"],
                 ["--environment", "local"], id="SSH 터미널은 반환된 핸들로 명령을 보낸다"),
    pytest.param(SSH, ["terminal", "close", "--terminal", "term_demo-a"], ["--environment", "local"],
                 id="SSH 터미널은 반환된 핸들로 닫는다"),
    pytest.param(PAIRED, ["diagnostics", "memory"], ["--environment", "demo-remote"],
                 id="페어링한 서버의 메모리 진단은 서버를 지정한다"),
    pytest.param(PAIRED, ["terminal", "create", "--worktree", "id:demo-worktree"], ["--environment", "demo-remote"],
                 id="페어링한 서버의 터미널 생성은 서버를 지정한다"),
    pytest.param(PAIRED, ["terminal", "read", "--terminal", "term_demo-a"], ["--environment", "demo-remote"],
                 id="페어링한 서버의 출력 읽기는 서버와 터미널을 지정한다"),
    pytest.param(PAIRED, ["terminal", "close", "--terminal", "term_demo-a"], ["--environment", "demo-remote"],
                 id="페어링한 서버의 터미널 닫기는 서버와 터미널을 지정한다"),
    pytest.param({**PAIRED, "name": "demo server", "selector": "--environment demo server"},
                 ["terminal", "send", "--terminal", "term_demo-a", "--text", "pwd"], ["--environment", "demo server"],
                 id="공백이 든 페어링 서버 이름을 한 인자로 전달한다"),
])
def test_Orca_명령은_호스트_종류에_맞는_인자를_붙인다(host, command, selector):
    # given
    invocation = [*command]

    # when
    arguments = rc.route(host, invocation)

    # then
    assert arguments == ["orca", *command, *selector, "--json"]


def test_SSH_출력을_읽으려면_작업_트리_대신_터미널_핸들이_필요하다():
    # given
    command = ["terminal", "read", "--worktree", "id:demo-worktree"]

    # when
    with pytest.raises(ValueError) as error:
        rc.route(SSH, command)

    # then
    assert "requires --terminal" in str(error.value)


def test_메모리_부족으로_대기하기_전에_원격_실행_규칙을_읽는다():
    # given
    instructions = ROOT / "instructions"

    # when
    guidance = {
        name: " ".join((instructions / name).read_text(encoding="utf-8").split())
        for name in ("session/common.md", "implementation-delegation.md", "cross-repository.md",
                     "orca-groups.md", "remote-compute.md")
    }

    # then
    assert ("If heavy work may exceed the memory recommendation, read [remote compute](../remote-compute.md)."
            in guidance["session/common.md"])
    assert (
        "If the peak exceeds the memory recommendation, read [remote compute](remote-compute.md)"
        " and combine any questions." in guidance["implementation-delegation.md"]
    )
    for name in ("cross-repository.md", "orca-groups.md"):
        assert "read [remote compute](remote-compute.md) before waiting" in guidance[name]
    assert "orca-worktree-status.md#cleanup-when-the-task-ends" in guidance["remote-compute.md"]
    assert "Keep any workspace with unpushed work" in guidance["remote-compute.md"]
