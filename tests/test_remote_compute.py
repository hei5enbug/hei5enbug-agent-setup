"""가짜 호스트와 메모리 수치로 작업을 옮길 조건과 Orca 명령 경로를 확인한다."""

import io
import json
import os
import sys
import tarfile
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
SSH = {"kind": "ssh", "id": "demo-id", "name": "demo-ssh", "selector": "--host ssh:demo-id", "connected": False}
BUILD = "Gradle build"
DEMO_SSH_HOSTS = [
    {"kind": "ssh", "id": f"demo-ssh-{number}", "name": f"demo-ssh-{number}",
     "selector": f"--host ssh:demo-ssh-{number}", "connected": False}
    for number in range(1, 6)
]


@pytest.fixture(autouse=True)
def fake_orca(tmp_path, monkeypatch):
    path = tmp_path / "orca"
    path.write_text(f"""#!{sys.executable}
import json, os, sys

args = sys.argv[1:]
if args == ["host", "list", "--json"]:
    if os.environ.get("DEMO_LIST_EXIT"):
        sys.exit("demo host list failed")
    print(os.environ["DEMO_HOST_LIST"])
elif args in (["diagnostics", "memory", "--environment", "runtime-demo", "--json"],
              ["diagnostics", "memory", "--environment", "runtime-demo-other", "--json"]):
    if args[3] == "runtime-demo" and os.environ.get("DEMO_MEMORY_EXIT"):
        sys.exit("demo memory probe failed")
    print(os.environ["DEMO_PAIRED_MEMORY"])
else:
    sys.exit("unexpected Orca arguments")
""", encoding="utf-8")
    path.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)

    def reply(hosts=None, mib=24576):
        monkeypatch.setenv("DEMO_HOST_LIST", json.dumps(
            {"ok": True, "result": {"hosts": hosts if hosts is not None else [LOCAL, *DEMO_SSH_HOSTS, PAIRED]}},
            indent=2,
        ))
        monkeypatch.setenv("DEMO_PAIRED_MEMORY", json.dumps(
            {"ok": True, "result": {"host": {"availableMemory": mib * 1024 * 1024 + 512}}},
        ))

    reply()
    return reply


@pytest.fixture
def build(tmp_path):
    path = tmp_path / "demo-app"
    path.mkdir()
    (path / "build.gradle.kts").touch()
    return {"name": BUILD, "kind": "build", "cwd": str(path), "repository": True, "extra_files": []}


def local(mib=1024, pressure=1):
    return {"available_mib": mib, "cpu_count": 8, "pressure": pressure}


def confirmed(**overrides):
    return {
        "commit": "fetchable", "protected_values_ready": True, "workspace": "/tmp/work/demo-stage",
        "preparation": ["Fetch the commit and create a child worktree."], **overrides,
    }


def reading(work=None, mib=24 * 1024):
    return {"available_mib": mib, "cpu_count": 16, "work": {BUILD: confirmed()} if work is None else work}


def cli(action, data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), action])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    rc.main()
    return json.loads(capsys.readouterr().out)


def test_확인이_SSH_목록_끝의_페어링_서버까지_조회한다(build, fake_orca, monkeypatch, capsys):
    """확인 결과에 모든 SSH 대상과 목록 끝의 페어링 서버에서 읽은 메모리가 들어간다."""
    # given
    work = {**build, "kind": "test"}
    monkeypatch.setattr(rc, "local_resources", local)

    # when
    checked = cli("check", {"work": [work]}, monkeypatch, capsys)

    # then
    assert checked["probe_hosts"]
    assert checked["work"][0]["estimated_mib"] == 1536
    assert checked.get("discovery") == {
        "hosts": [*DEMO_SSH_HOSTS, PAIRED],
        "paired_memory": {"runtime-demo": {"available_mib": 24576}},
        "ssh_needing_readings": [f"demo-ssh-{number}" for number in range(1, 6)],
    }


def test_한_서버의_조회가_실패해도_다른_페어링_서버를_조회한다(build, fake_orca, monkeypatch):
    """먼저 나온 서버의 조회 실패를 남기고 뒤에 나온 서버에서도 메모리를 읽는다."""
    # given
    second = {**PAIRED, "id": "runtime-demo-other", "name": "demo-other", "selector": "--environment demo-other"}
    fake_orca([LOCAL, PAIRED, second])
    monkeypatch.setenv("DEMO_MEMORY_EXIT", "1")

    # when
    checked = rc.check({"work": [build]}, local())

    # then
    assert checked.get("discovery", {}).get("hosts") == [PAIRED, second]
    memory = checked["discovery"]["paired_memory"]
    assert "demo memory probe failed" in memory["runtime-demo"]["error"]
    assert memory["runtime-demo-other"] == {"available_mib": 24576}


def test_실행을_중지할지_묻는_질문에도_발견한_호스트를_모두_알린다(build, fake_orca, monkeypatch, capsys):
    """결과를 잃을 수 있어 중단 승인이 필요한 경우에도 메모리를 읽은 서버와 모든 SSH 대상을 알린다."""
    # given
    checked = rc.check({"work": [{**build, "state": "running"}]}, local(8192, 2))
    data = {"check": checked, "host_list": {"result": {"hosts": [PAIRED]}},
            "readings": {"runtime-demo": reading({BUILD: confirmed(file_channel="SFTP")})}}

    # when
    offered = cli("offer", data, monkeypatch, capsys)

    # then
    question, = offered["question"]
    assert question["kind"] == "stop_running"
    reasons = {row["host"]: row["reason"] for row in question.get("blocked", [])}
    assert reasons["demo-remote"] == "reachable with 24576 MiB available"
    assert all("connected: false" in reasons[host["name"]] for host in DEMO_SSH_HOSTS)


@pytest.mark.parametrize(("readings", "legacy_hosts", "detail"), [
    ({}, None, "requirements on this host are unconfirmed"),
    ({}, DEMO_SSH_HOSTS[:4], "requirements on this host are unconfirmed"),
    ({"runtime-demo": reading({BUILD: {"blocker": "no JDK installed"}}, 30000)}, None, "no JDK installed"),
])
def test_배치_질문은_호스트마다_발견한_상태를_먼저_알린다(
    build, fake_orca, monkeypatch, capsys, readings, legacy_hosts, detail,
):
    """호출자가 측정값이나 일부 목록만 넘겨도 확인 결과의 모든 호스트와 명령별 차단 사유를 알린다."""
    # given
    checked = rc.check({"work": [{**build, "kind": "test"}]}, local())
    data = {"check": checked, "readings": readings}
    if legacy_hosts is not None:
        data["host_list"] = {"ok": True, "result": {"hosts": legacy_hosts}}

    # when
    offered = cli("offer", data, monkeypatch, capsys)

    # then
    question, = offered["question"]
    reasons = {row["host"]: row["reason"] for row in question["blocked"]}
    assert set(reasons) == {"local", "demo-remote", *(host["name"] for host in DEMO_SSH_HOSTS)}
    assert reasons["demo-remote"] == f"reachable with 24576 MiB available; {detail}"
    assert all(reasons[host["name"]] == "available memory could not be confirmed; Orca reports connected: false"
               for host in DEMO_SSH_HOSTS)
    blocked, = offered["blocked"]
    assert blocked["reasons"] == question["blocked"]
    assert "demo-remote: reachable with 24576 MiB available" in blocked["line"]


def test_페어링_메모리와_명령_근거로_테스트를_배치한다(build, fake_orca, monkeypatch, capsys):
    """페어링 서버에서 읽은 메모리와 호출자가 확인한 준비 상태만으로 질문 없이 테스트를 배치한다."""
    # given
    checked = rc.check({"work": [{**build, "kind": "test"}]}, local())
    data = {"check": checked, "readings": {"runtime-demo": {"work": {BUILD: confirmed()}}}}

    # when
    offered = cli("offer", data, monkeypatch, capsys)

    # then
    assert offered["question"] is None
    placement, = offered["placements"]
    assert placement["host"] == PAIRED
    assert "24576 MiB available" in placement["line"]


@pytest.mark.parametrize(("failure", "detail"), [
    ("exit", "demo memory probe failed"),
    ("envelope", "demo server did not answer"),
    ("invalid", "invalid result.host.availableMemory"),
])
def test_실패한_메모리_조회는_호출자의_수치로_대체하지_않는다(
    build, fake_orca, monkeypatch, capsys, failure, detail,
):
    """페어링 서버 조회가 실패하면 호출자 수치가 충분해도 배치하지 않고 실패 이유를 알려 준다."""
    # given
    if failure == "exit":
        monkeypatch.setenv("DEMO_MEMORY_EXIT", "1")
    else:
        payload = ({"ok": False, "error": {"message": detail}} if failure == "envelope"
                   else {"ok": True, "result": {"host": {"availableMemory": True}}})
        monkeypatch.setenv("DEMO_PAIRED_MEMORY", json.dumps(payload))
    checked = rc.check({"work": [{**build, "kind": "test"}]}, local())
    data = {
        "check": checked, "host_list": {"result": {"hosts": [*DEMO_SSH_HOSTS, PAIRED]}},
        "readings": {"runtime-demo": reading(mib=30000)},
    }

    # when
    offered = cli("offer", data, monkeypatch, capsys)

    # then
    assert offered["placements"] == []
    reasons = {row["host"]: row["reason"] for row in offered["question"][0]["blocked"]}
    assert "unconfirmed" in reasons["demo-remote"] and detail in reasons["demo-remote"]
    assert all("connected: false" in reasons[host["name"]] for host in DEMO_SSH_HOSTS)


@pytest.mark.parametrize(("failure", "detail"), [
    ("exit", "demo host list failed"),
    ("truncated", "returned invalid JSON"),
    ("empty", "no remote host is listed"),
])
def test_호스트_목록_실패와_빈_목록을_구분한다(build, fake_orca, monkeypatch, capsys, failure, detail):
    """호스트 목록 조회 실패와 원격 호스트가 없는 목록은 서로 다른 차단 사유를 반환한다."""
    # given
    fake_orca([LOCAL])
    if failure == "exit":
        monkeypatch.setenv("DEMO_LIST_EXIT", "1")
    if failure == "truncated":
        monkeypatch.setenv("DEMO_HOST_LIST", '{"result": {"hosts": [')
    checked = rc.check({"work": [{**build, "kind": "test"}]}, local())

    # when
    offered = cli("offer", {"check": checked}, monkeypatch, capsys)

    # then
    assert offered["placements"] == []
    remote, = [row for row in offered["blocked"][0]["reasons"] if row["host"] != "local"]
    assert remote["host"] == "remote"
    assert detail in remote["reason"]
    assert ("orca host list" in remote["reason"]) == (failure != "empty")


def test_원격_연산_지침은_스크립트가_찾은_호스트의_실행_근거만_요구한다():
    """원격 연산 지침은 스크립트에 조회를 맡기고 현재 요청에서 확인한 명령 차단 사유만 요구한다."""
    # given
    path = ROOT / "instructions" / "remote-compute.md"

    # when
    guidance = " ".join(path.read_text(encoding="utf-8").split())

    # then
    assert "orca host list" not in guidance and "orca diagnostics memory" not in guidance
    assert "`host_list`" not in guidance and "Give each the `host` row" not in guidance
    assert "`ssh_needing_readings`" in guidance and "`host_id`" in guidance
    assert "Set a `blocker` only from a check run on that host in the current request" in guidance
    assert "never use `blocker` for connection state" in guidance


@pytest.mark.parametrize(("memory", "pressure", "shortfall", "remote_mib"), [
    (1024, 1, 512, 24576),
    (8192, 2, 0, 24576),
    (8192, 4, 0, 2048),
    (1024, 2, 512, 24576),
])
def test_메모리가_부족하거나_압박을_받으면_질문_없이_원격에서_실행한다(build, memory, pressure, shortfall, remote_mib, fake_orca):
    """부족한 메모리나 경고 이상 압박에서 준비된 원격 호스트를 선택하고 양쪽 가용 메모리를 알린다."""
    # given
    fake_orca(mib=remote_mib)
    plan = rc.check({"work": [build]}, local(memory, pressure))

    # when
    result = rc.offer(plan, {"runtime-demo": reading()})

    # then
    placement, = result["placements"]
    assert plan["probe_hosts"]
    assert plan["local"]["shortfall_mib"] == shortfall
    assert result["question"] is None
    assert placement["name"] == BUILD
    assert placement["placement"] == "demo-remote"
    assert placement["preparation"] == ["Fetch the commit and create a child worktree."]
    assert f"local {memory} MiB available" in placement["line"]
    assert f"demo-remote {remote_mib} MiB available" in placement["line"]


@pytest.mark.parametrize("memory", [1536, 2048])
def test_원격_메모리가_추정치와_같아도_배치하고_다음_명령에는_남은_용량을_쓴다(build, memory, fake_orca):
    """빌드 하나에 배정한 메모리는 같은 묶음의 다음 빌드에 다시 배정하지 않는다."""
    # given
    fake_orca([LOCAL, PAIRED], mib=memory)
    plan = rc.check({"work": [build, {**build, "name": "second build"}]}, local())
    evidence = {BUILD: confirmed(), "second build": confirmed()}

    # when
    result = rc.offer(plan, {"runtime-demo": reading(evidence)})

    # then
    placement, = result["placements"]
    question, = result["question"]
    assert placement["name"] == BUILD
    assert placement["placement"] == "demo-remote"
    assert question["name"] == "second build"
    assert question["blocked"][1] == {
        "host": "demo-remote", "reason": f"reachable with {memory} MiB available; {memory - 1536} MiB remains, below the 1536 MiB estimate",
    }


def test_다음_명령은_배정하고_남은_메모리가_더_큰_호스트를_쓴다(build, fake_orca):
    """같은 묶음의 두 번째 빌드는 앞서 사용한 추정치를 빼고 두 호스트를 다시 비교한다."""
    # given
    fake_orca([LOCAL, PAIRED, SSH], mib=4096)
    plan = rc.check({"work": [build, {**build, "name": "second build"}]}, local())
    evidence = {BUILD: confirmed(), "second build": confirmed()}

    # when
    result = rc.offer(plan, {
        "runtime-demo": reading(evidence), "demo-id": reading(evidence, 3072),
    })

    # then
    assert [placement["host"]["name"] for placement in result["placements"]] == ["demo-remote", "demo-ssh"]
    assert result["question"] is None


@pytest.mark.parametrize("asked", [False, True])
def test_병렬_답변은_실행_위치와_독립적이다(build, asked, monkeypatch, capsys, fake_orca):
    """병렬 질문에 답했어도 자동 배치는 계속하고 답한 병렬 질문은 반복하지 않는다."""
    # given
    parallel = {"recommendation": 1, "reason": "1024 MiB available", "planned_peak": 3}
    data = {
        "check": rc.check({"work": [build], "asked": asked}, local()),
        "readings": {"runtime-demo": reading()},
        "parallel": parallel,
    }
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "offer"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))

    # when
    code = rc.main()

    # then
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["question"] is None
    assert result["placements"][0]["placement"] == "demo-remote"
    assert result["parallel_question"] == (None if asked else parallel)


@pytest.mark.parametrize(("request_state", "memory", "reason"), [
    ({}, 8192, "normal memory pressure and no shortfall"),
    ({}, 1536, "normal memory pressure and no shortfall"),
    ({"placement": "local"}, 1024, "the user named placements"),
    ({"placement": "demo-remote"}, 1024, "the user named placements"),
])
def test_호스트를_조회하지_않는_이유를_알려준다(build, request_state, memory, reason):
    """가용 메모리가 충분하거나 사용자가 위치를 지정하면 조회 없이 그 이유를 반환한다."""
    # given
    request = {"work": [build], **request_state}

    # when
    plan = rc.check(request, local(memory))

    # then
    assert not plan["probe_hosts"]
    assert reason in plan["reason"]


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


@pytest.mark.parametrize(("jobs", "second_choice"), [
    ([], {"action": "skip"}),
    (["demo-job"], {"action": "wait", "job": "demo-job"}),
])
def test_가용_호스트가_없으면_로컬_실행이나_다른_선택을_묻는다(build, jobs, second_choice, fake_orca):
    """메모리가 모자란 호스트를 선택지에서 빼고, 알고 있는 실행 중인 작업만 이름으로 제시한다."""
    # given
    fake_orca([LOCAL, PAIRED, SSH], mib=512)
    plan = rc.check({"work": [build], "running_jobs": jobs}, local())

    # when
    result = rc.offer(plan, {"runtime-demo": reading()})

    # then
    question, = result["question"]
    assert result["placements"] == []
    assert question["options"] == [{"action": "run_locally"}, second_choice]
    assert question["blocked"][1]["host"] == "demo-remote"
    assert "512 MiB remains" in question["blocked"][1]["reason"]
    assert question["blocked"][2] == {
        "host": "demo-ssh", "reason": "available memory could not be confirmed; Orca reports connected: false",
    }


@pytest.mark.parametrize("placement", [None, "demo-remote"])
def test_에이전트_세션은_사용자가_다른_호스트를_지정할_때만_로컬을_벗어난다(build, placement):
    """에이전트 세션은 메모리 압박 중에도 사용자가 지정하지 않으면 로컬 실행 가드를 거친다."""
    # given
    agent = {**build, "name": "demo worker", "kind": "agent", "placement": placement}
    plan = rc.check({"work": [agent]}, local(1024, 2))

    # when
    result = rc.offer(plan, {"runtime-demo": reading({"demo worker": confirmed()})})

    # then
    assert not plan["probe_hosts"]
    assert result["question"] is None
    assert result["placements"] == [{
        "name": "demo worker", "placement": placement or "local",
        "reason": "user placement" if placement else "local launch guard",
    }]


def test_명령에_지정한_위치는_다음_명령의_호스트_조회를_막지_않는다(build, fake_orca):
    """한 명령에 지정된 로컬 위치가 같은 묶음의 다른 명령을 로컬로 강제하지 않는다."""
    # given
    other = {**build, "name": "second build"}
    plan = rc.check({"work": [{**build, "placement": "local"}, other]}, local())

    # when
    result = rc.offer(plan, {"runtime-demo": reading({"second build": confirmed()})})

    # then
    assert plan["probe_hosts"]
    assert [placement["placement"] for placement in result["placements"]] == ["local", "demo-remote"]


@pytest.mark.parametrize(("evidence", "reason"), [
    ({"file_channel": None}, "no confirmed file channel for data/demo-input.csv"),
    ({"protected_values_ready": False}, "required protected values on this host are unconfirmed"),
    ({"blocker": "required credential unavailable"}, "required credential unavailable"),
    ({"workspace": ""}, "no confirmed execution workspace"),
    ({"commit": "unknown"}, "the required commit has no confirmed route to this host"),
])
def test_준비가_확인되지_않은_호스트의_차단_사유를_알려준다(build, evidence, reason, fake_orca):
    """원격에서 준비하지 못한 입력, 보호 값, 워크스페이스 또는 커밋의 사유를 질문에 포함한다."""
    # given
    build["extra_files"] = ["data/demo-input.csv"]
    plan = rc.check({"work": [build]}, local())
    reading_for_build = reading({BUILD: confirmed(**{"file_channel": "SFTP", **evidence})})

    # when
    result = rc.offer(plan, {"runtime-demo": reading_for_build})

    # then
    assert not result["placements"]
    assert result["question"][0]["blocked"][1] == {
        "host": "demo-remote", "reason": f"reachable with 24576 MiB available; {reason}",
    }


def test_정상_압박에서는_실행_중인_빌드의_메모리를_다시_예약하지_않는다(build):
    """Gradle 빌드가 이미 실행 중이면 가용 메모리가 추정치보다 적어도 조회 없이 계속 실행한다."""
    # given
    work = {**build, "state": "running", "finished_results_saved": True}
    plan = rc.check({"work": [work]}, local(1200, 1))
    evidence = {BUILD: confirmed(file_channel="SFTP")}

    # when
    result = rc.offer(plan, {"runtime-demo": reading(evidence)})

    # then
    assert plan["work"][0]["estimated_mib"] == 1536
    assert plan["local"]["shortfall_mib"] == 0
    assert not plan["probe_hosts"]
    assert result["question"] is None
    placement, = result["placements"]
    assert (placement["placement"], placement["action"]) == ("local", "keep_running")


@pytest.mark.parametrize(("channel", "saved", "action"), [
    ("Taildrop", True, "move_unfinished"),
    ("Taildrop", False, "stop_running"),
    (None, True, None),
])
def test_실행_중인_작업은_전송_경로와_저장된_결과를_확인한_뒤_옮긴다(tmp_path, channel, saved, action, fake_orca):
    """병렬 답변 후 경고가 발생해도 조회하고, 결과나 전송 경로가 준비되기 전에는 작업을 중단하지 않는다."""
    # given
    job = {
        "name": "demo analysis", "kind": "data", "cwd": str(tmp_path), "repository": False,
        "state": "running", "finished_results_saved": saved,
    }
    plan = rc.check({"work": [job], "asked": True, "heavy_started": True}, local(8192, 2))
    evidence = {"demo analysis": confirmed(file_channel=channel)}

    # when
    result = rc.offer(plan, {"runtime-demo": reading(evidence)})

    # then
    assert plan["probe_hosts"]
    assert result["parallel_question"] is None
    if action == "move_unfinished":
        placement, = result["placements"]
        assert placement["action"] == "move_unfinished"
        assert placement["file_channel"] == "Taildrop"
        assert result["question"] is None
    elif action == "stop_running":
        assert not result["placements"]
        assert result["question"][0]["kind"] == "stop_running"
    else:
        assert not result["placements"]
        assert result["question"] is None
        assert "no confirmed file channel" in result["blocked"][0]["line"]


@pytest.mark.parametrize(("state", "memory", "pressure"), [
    ("pending", 1024, 1),
    ("killed", 8192, 2),
])
def test_푸시가_필요하면_승인_전에는_빌드를_배치하지_않는다(build, state, memory, pressure, fake_orca):
    """외부에서 종료된 빌드도 원격 실행에 푸시가 필요하면 승인부터 요청한다."""
    # given
    plan = rc.check({"work": [{**build, "state": state}]}, local(memory, pressure))
    work = {BUILD: confirmed(commit="push")}

    # when
    result = rc.offer(plan, {"runtime-demo": reading(work)})

    # then
    question, = result["question"]
    assert not result["placements"]
    assert question["kind"] == "approval"
    assert question["host"] == "demo-remote"
    assert question["reason"] == "push the required commit"
    assert question["options"] == [{"action": "approve"}, {"action": "decline"}]


@pytest.mark.parametrize("remote_mib", [512, 1536])
def test_외부에서_종료한_명령은_경고가_사라져도_로컬에서_재시작하지_않는다(build, remote_mib, fake_orca):
    """외부 종료 뒤에는 원격에서만 재실행하고, 원격이 막히면 질문 없이 실패 이유를 알린다."""
    # given
    fake_orca(mib=remote_mib)
    plan = rc.check({"work": [{**build, "state": "killed", "placement": "local"}]}, local(8192))

    # when
    result = rc.offer(plan, {"runtime-demo": reading()})

    # then
    assert plan["probe_hosts"]
    assert result["question"] is None
    if remote_mib == 1536:
        assert result["placements"][0]["placement"] == "demo-remote"
    else:
        assert result["placements"] == []
        assert f"{BUILD} did not finish" in result["blocked"][0]["line"]


def test_아카이브에는_명시한_필수_파일과_저장된_결과만_들어간다(tmp_path):
    """파일 두 개만 명시하면 같은 폴더의 보호 파일과 다른 결과는 아카이브에 포함하지 않는다."""
    # given
    root = tmp_path / "demo-data"
    root.mkdir()
    (root / "parts").mkdir()
    (root / "parts" / "p1").write_text("saved", encoding="utf-8")
    (root / "input.csv").write_text("input", encoding="utf-8")
    (root / ".env").write_text("DEMO_VALUE=fictional", encoding="utf-8")
    output = tmp_path / "archive.tar.gz"

    # when
    rc.archive_inputs(root, ["input.csv", "parts/p1"], output)

    # then
    with tarfile.open(output) as archive:
        assert archive.getnames() == ["input.csv", "parts/p1"]
        assert archive.extractfile("parts/p1").read() == b"saved"


@pytest.mark.parametrize("name", [".env", "alias", ".", "../outside"])
def test_보호_파일이나_링크와_폴더를_명시해도_아카이브를_만들지_않는다(tmp_path, name):
    """명시한 목록에도 보호 파일, 심볼릭 링크, 디렉터리나 작업 폴더 밖 경로가 들어갈 수 없다."""
    # given
    root = tmp_path / "demo-data"
    root.mkdir()
    (root / ".env").write_text("DEMO_VALUE=fictional", encoding="utf-8")
    (root / "alias").symlink_to(".env")
    (tmp_path / "outside").touch()
    output = tmp_path / "archive.tar.gz"

    # when
    with pytest.raises(ValueError):
        rc.archive_inputs(root, [name], output)

    # then
    assert not output.exists()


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


def test_세션_시작이_메모리_부족으로_막히면_원격_실행과_차단_규칙을_따른다():
    # given
    instructions = ROOT / "instructions"

    # when
    guidance = {
        name: " ".join((instructions / name).read_text(encoding="utf-8").split())
        for name in ("session/common.md", "implementation-delegation.md", "cross-repository.md",
                     "orca-groups.md", "remote-compute.md")
    }

    # then
    assert ("Before heavy work, read [remote compute](../remote-compute.md)."
            in guidance["session/common.md"])
    assert (
        "If the peak exceeds the memory recommendation, read [remote compute](remote-compute.md)"
        " and combine any questions." in guidance["implementation-delegation.md"]
    )
    assert "follow [remote compute](remote-compute.md)" in guidance["cross-repository.md"]
    assert "follow the low-memory rule in [Session placement](cross-repository.md#session-placement)" in guidance["orca-groups.md"]
    assert "Report only the blocked task and continue independent work. Do not poll memory." in guidance["cross-repository.md"]
    assert "names a paired environment with room, start the session there now without asking" in guidance["remote-compute.md"]
    assert "orca-worktree-status.md#cleanup-when-the-task-ends" in guidance["remote-compute.md"]
    assert "Keep any workspace with unpushed work" in guidance["remote-compute.md"]
