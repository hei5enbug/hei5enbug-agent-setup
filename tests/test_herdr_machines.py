"""Herdr에 추가한 기기를 무거운 작업의 호스트로 쓰는 규칙을 가짜 hc로 확인한다."""

import json
import os
import sys
from pathlib import Path

import pytest

import test_role_runner_remote as runner_case
from test_remote_compute import BUILD, DEMO_SSH_HOSTS, LOCAL, PAIRED, build, confirmed, fake_orca, local, rc  # noqa: F401
from test_role_runner_remote import world  # noqa: F401

import herdr_machines
import orca_placement_memory

FAKE_HC = """#!{python}
import base64, json, os, pathlib, subprocess, sys

state = pathlib.Path(os.environ["FAKE_HC"])
args = [word for word in sys.argv[1:] if word != "--json"]
with open(state / "calls.jsonl", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
table = state / "terminals.json"
terminals = json.loads(table.read_text()) if table.exists() else []
remote = {{**os.environ, "PATH": f"{{state}}/bin:{{os.environ['PATH']}}", "TMPDIR": str(state)}}


def option(flag):
    return args[args.index(flag) + 1] if flag in args else None


def find(address):
    return next(item for item in terminals if item["address"] == address)


if args[:2] == ["machine", "ls"]:
    print(json.dumps({{"machines": json.loads(os.environ["DEMO_MACHINES"])}}))
elif args[0] == "exec":
    words = args[args.index("--") + 1:]
    name = option("--on")
    if "uname -s" in " ".join(words):
        answer = json.loads(os.environ["DEMO_READINGS"]).get(name)
        sys.exit("no answer") if answer is None else print(answer)
    else:
        fed = sys.stdin.buffer.read() if "-i" in args else b""
        done = subprocess.run(words, input=fed, capture_output=True, env=remote)
        if os.environ.get("DEMO_DAMAGE") and words[0] == "cat":
            done.stdout = b"damaged"
        if "--json" in sys.argv:
            print(json.dumps({{"code": done.returncode, "stdout": base64.b64encode(done.stdout).decode()}}))
            sys.exit(0)
        sys.stdout.buffer.write(done.stdout)
        sys.exit(done.returncode)
elif args[:2] == ["file", "write"]:
    pathlib.Path(args[-1]).write_bytes(sys.stdin.buffer.read())
elif args[0] == "run":
    words = args[args.index("--") + 1:]
    done = subprocess.run(words, capture_output=True, text=True, cwd=option("--cwd"), env=remote)
    address = f"{{option('--on')}}/t{{len(terminals) + 1}}"
    terminals.append({{"address": address, "state": "finished", "cwd": option("--cwd"), "exit_code": done.returncode,
                      "labels": dict([option("--label").split("=", 1)]) if option("--label") else {{}}}})
    print(json.dumps({{"address": address}}))
elif args[0] == "wait":
    print(json.dumps({{"ended": True, "exit_code": find(args[1])["exit_code"]}}))
elif args[0] == "ls":
    print(json.dumps({{"terminals": [{{key: item[key] for key in ("address", "state", "cwd")}} for item in terminals]}}))
elif args[0] == "get":
    print(json.dumps(find(args[1])))
elif args[0] == "rm":
    terminals.remove(find(args[1]))
elif args[0] != "kill":
    sys.exit("unexpected hc arguments")
table.write_text(json.dumps(terminals))
"""
MACHINE = {"id": "core-demo", "name": "demo-box", "host": "demo-box", "target": "demo@demo.example.com", "state": "connected", "version": "0.1.23"}
READING = "cpu=16\nmachine=UNIQUE-DEMO\nkib=25165824"


@pytest.fixture
def herdr(tmp_path, monkeypatch):
    """켜져 있는 코어와 기기 demo-box를 흉내 낸다. 원격 폴더는 이 기기의 시험용 폴더다."""
    state = tmp_path / "herdr-machine"
    (state / "bin").mkdir(parents=True)
    for path, text in ((tmp_path / "herdr-bin" / "hc", FAKE_HC.format(python=sys.executable)), (state / "bin" / "lsof", "#!/bin/sh\necho $PPID\n")):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "herdr-bin"), prepend=os.pathsep)
    monkeypatch.setenv("FAKE_HC", str(state))
    monkeypatch.setenv("DEMO_MACHINES", json.dumps([MACHINE]))
    monkeypatch.setenv("DEMO_READINGS", json.dumps({"demo-box": READING}))
    monkeypatch.setattr(herdr_machines.herdr_core, "running", lambda env=None: True)
    monkeypatch.setattr(herdr_machines, "address", lambda target: str(target).rpartition("@")[2])
    return state


def calls(state):
    path = state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_Orca가_없어도_Herdr_기기에_테스트를_배치한다(build, herdr, monkeypatch):
    """Orca 조회 실패가 Herdr 기기를 가리지 않고, 메모리와 CPU는 스크립트가 직접 읽는다."""
    # given
    monkeypatch.setattr(rc, "orca_result", lambda *command: (_ for _ in ()).throw(ValueError("orca host list failed")))
    checked = rc.check({"work": [build]}, local())
    evidence = {"herdr:core-demo": {"work": {BUILD: confirmed(workspace=None, file_channel="hc file")}}}
    # when
    offered = rc.offer(checked, evidence)
    # then
    assert checked["discovery"]["herdr_memory"]["herdr:core-demo"] == {"cpu_count": 16, "machine": "UNIQUE-DEMO", "available_mib": 24576}
    assert [placed["placement"] for placed in offered["placements"]] == ["demo-box"]


def test_코어가_꺼져_있으면_결과가_예전과_같고_hc를_실행하지_않는다(build, herdr, monkeypatch):
    """hc 명령은 꺼진 코어를 켜므로 소켓을 먼저 확인한다."""
    # given
    monkeypatch.setattr(herdr_machines.herdr_core, "running", lambda env=None: False)
    # when
    found = rc.discover_hosts()
    # then
    assert found == rc.orca_hosts() and set(found) == {"hosts", "paired_memory", "ssh_needing_readings"}
    assert calls(herdr) == []


@pytest.mark.parametrize("known", ["machine", "address"])
def test_두_앱에_다른_이름으로_있는_기기는_메모리를_한_번만_예약한다(build, herdr, monkeypatch, known):
    """기기의 고정 값이 같거나, 그 값을 읽지 못했으면 주소가 같을 때 하나의 호스트로 본다."""
    # given
    second = {**build, "name": "second build"}
    size = rc.parallel_limit.run_memory_mib(build["cwd"])
    monkeypatch.setenv("DEMO_READINGS", json.dumps({"demo-box": f"cpu=8\nmachine=UNIQUE-DEMO\nkib={int(size * 1.5) * 1024}"}))
    monkeypatch.setattr(herdr_machines, "orca_addresses", lambda hosts: {"runtime-demo": ["demo.example.com"]} if known == "address" else {})
    checked = rc.check({"work": [build, second]}, local())
    checked["discovery"]["paired_memory"]["runtime-demo"] = {"available_mib": int(size * 1.5)}
    evidence = {"work": {name: confirmed() for name in (BUILD, "second build")}, **({"machine": "UNIQUE-DEMO"} if known == "machine" else {})}
    # when
    offered = rc.offer(checked, {"runtime-demo": evidence})
    # then
    assert [placed["placement"] for placed in offered["placements"]] == ["demo-remote"]
    assert [blocked["name"] for blocked in offered["blocked"]] == ["second build"]


def test_고정_값이_다르면_주소가_같아도_두_호스트다(herdr):
    """중계 서버처럼 주소를 함께 쓰는 두 기기를 합치지 않는다."""
    # given
    rows = [{"host": {"id": name}, "machine": name} for name in ("a", "b")]
    # when
    same = rc.same_machine(*rows, {"a": ["demo.example.com"], "b": ["demo.example.com"]})
    # then
    assert same is False


def test_로그인이_필요한_기기는_후보가_아니고_로그인_명령을_알린다(herdr, monkeypatch):
    """닿지 않는 기기는 이유와 함께 남기고, 로그인이 필요한 기기에는 명령을 보내지 않는다."""
    # given
    monkeypatch.setenv("DEMO_MACHINES", json.dumps([{**MACHINE, "state": "needs_login"}, {**MACHINE, "id": "far", "name": "far-box", "state": "unreachable"}]))
    # when
    found = rc.discover_hosts()
    # then
    assert [host["name"] for host in found["hosts"] if host["kind"] == "herdr"] == ["far-box"]
    assert found["needs_login"] == [{"name": "demo-box", "command": "hc machine login demo-box"}]
    assert found["herdr_memory"]["herdr:far"] == {"error": "Herdr reports unreachable"}
    assert not [call for call in calls(herdr) if call[0] == "exec"]


@pytest.mark.parametrize("damage", ["", "1"])
def test_시험_파일이_그대로_돌아와야_폴더를_쓴다(herdr, monkeypatch, damage):
    """체크섬이 다르면 그 기기에 배치하지 않고, 만들었던 폴더를 지운다."""
    # given
    monkeypatch.setenv("DEMO_DAMAGE", damage)
    # when
    opened = herdr_machines.open_folder("demo-box")
    # then
    folders = list(herdr.glob("remote-compute.*"))
    if damage:
        assert "another checksum" in opened["blocker"] and folders == []
        assert "another checksum" in rc.blocked_reason({"repository": True, "state": "pending"}, opened, "herdr")
    else:
        assert [str(folder.resolve()) for folder in folders] == [opened["workspace"]] and list(folders[0].iterdir()) == []


def test_정리는_이_작업의_터미널과_폴더만_지운다(herdr):
    """전부터 있던 터미널과 사용자가 그 폴더에서 연 터미널은 남고, 아직 실행 중인 터미널이 있으면 아무것도 지우지 않는다."""
    # given
    folder = herdr_machines.open_folder("demo-box")["workspace"]
    label = {"remote-compute": Path(folder).name}
    before = {"address": "demo-box/t1", "state": "live", "cwd": "/home/test"}
    theirs = {"address": "demo-box/t3", "state": "finished", "cwd": folder, "labels": {}}
    own = {"address": "demo-box/t2", "state": "live", "cwd": folder, "labels": label}
    table = herdr / "terminals.json"
    table.write_text(json.dumps([before, theirs, own]))
    # when
    running = herdr_machines.clean("demo-box", folder)
    table.write_text(json.dumps([before, theirs, {**own, "state": "finished"}]))
    done = herdr_machines.clean("demo-box", folder)
    # then
    assert running == {"kept": folder, "reason": "still running: demo-box/t2"}
    assert done == {"removed": folder, "terminals": ["demo-box/t2"]}
    assert json.loads(table.read_text()) == [before, theirs] and not Path(folder).exists()


@pytest.mark.parametrize("folder", ["/", "/home/test", "/tmp/remote-compute.ab/..", "remote-compute.abcdef"])
def test_정리는_probe가_연_폴더가_아니면_거부한다(herdr, folder):
    """다른 경로를 넘기면 아무 명령도 보내지 않는다."""
    # given / when / then
    with pytest.raises(ValueError):
        herdr_machines.clean("demo-box", folder)
    assert calls(herdr) == []


def test_자식_실행의_빌드도_Herdr_기기로_옮기고_흔적을_지운다(world, herdr, monkeypatch):
    """워크스페이스와 전송 명령 없이도 스냅샷을 보내 실행하고, 종료 코드와 출력을 돌려준 뒤 터미널과 폴더를 지운다."""
    # given
    monkeypatch.setenv("DEMO_HOSTS", json.dumps([runner_case.LOCAL]))
    plan = runner_case.plan_of(world, hosts=[{"host_id": "herdr:core-demo", "protected_values_ready": True}])
    service, mailbox = runner_case.serve(world, plan)
    # when
    try:
        result = runner_case.client(world, mailbox)
    finally:
        service.stop()
    # then
    move = service.evidence()["remote_moves"][0]
    assert result.returncode == move["exit"] == 0, result.stderr
    assert (move["host"], move["terminal"], move["cleanup"]) == ("demo-box", "closed", "removed")
    assert list(herdr.glob("remote-compute.*")) == [] and json.loads((herdr / "terminals.json").read_text()) == []


def test_메모리가_부족한_세션_시작은_여유_있는_Herdr_기기도_알린다(herdr, monkeypatch):
    """Orca에 페어링한 서버가 없어도 Herdr 기기에서 시작하는 명령을 안내한다."""
    # given
    monkeypatch.setattr(orca_placement_memory, "memory_threshold_mb", lambda: 4096)
    monkeypatch.setattr(orca_placement_memory.session_memory, "available_mb", lambda: 1000)
    monkeypatch.setattr(orca_placement_memory, "_read", lambda commands, cutoff: {})
    monkeypatch.setattr(orca_placement_memory, "HERDR_SECONDS", 10)
    # when
    reason = orca_placement_memory.memory_reason([("local", "")], "low: {available} of {threshold}")
    # then
    assert "demo-box (24576 MB)" in reason and "hc run --bg --on demo-box" in reason
