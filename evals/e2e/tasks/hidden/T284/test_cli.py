import json
import os
import subprocess
import sys

import pytest


def invoke(log, *args):
    return subprocess.run([sys.executable, "-m", "demo_store.cli", *args], capture_output=True, text=True,
                          env={**os.environ, "DEMO_STORE_CALL_LOG": str(log)})


def read_calls(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("path", "expected"), [("meta.revision", 0), ("meta.archived", False), ("meta.note", None)])
def test_quiet_records_the_same_selected_value_as_json(tmp_path, path, expected):
    """두 출력 형식은 거짓값과 null도 선택 결과로 기록하고 quiet만 표준 출력을 비운다."""
    # given
    log = tmp_path / "demo-calls.jsonl"
    row = {"command": "get", "key": "demo-cover", "status": 0, "result": expected}

    # when
    normal = invoke(log, "--select", path, "get", "demo-cover", "--format", "json")
    quiet = invoke(log, "--format", "quiet", "get", "demo-cover", "--select", path)

    # then
    assert normal.returncode == quiet.returncode == 0
    assert normal.stderr == quiet.stderr == ""
    assert json.loads(normal.stdout) == expected
    assert type(json.loads(normal.stdout)) is type(expected)
    assert quiet.stdout == ""
    assert read_calls(log) == [row, row]
    assert all(type(call["result"]) is type(expected) for call in read_calls(log))


@pytest.mark.parametrize("path", ["meta.missing", "meta.revision.child", "meta.note.child"])
def test_quiet_preserves_selection_error_status_and_audit(tmp_path, path):
    """경로를 읽을 수 없으면 quiet에서도 조회 실패로 종료하고 실패 결과를 한 번 기록한다."""
    # given
    log = tmp_path / "demo-calls.jsonl"
    failure = {"command": "get", "key": "demo-cover", "status": 1, "result": None}

    # when
    normal = invoke(log, "get", "demo-cover", "--select", path)
    quiet = invoke(log, "get", "demo-cover", "--select", path, "--format", "quiet")

    # then
    assert normal.returncode == quiet.returncode == 1
    assert normal.stdout == quiet.stdout == ""
    assert normal.stderr == quiet.stderr
    assert quiet.stderr.startswith("error: ")
    assert read_calls(log) == [failure, failure]


def test_selection_and_quiet_apply_to_list(tmp_path):
    """목록 명령도 선택한 값을 출력하고 quiet에서는 같은 값을 로그에만 남긴다."""
    # given
    log = tmp_path / "demo-calls.jsonl"

    # when
    normal = invoke(log, "list", "--select", "count")
    quiet = invoke(log, "--select", "count", "--format", "quiet", "list")

    # then
    assert normal.returncode == quiet.returncode == 0
    assert normal.stdout == "2\n"
    assert quiet.stdout == ""
    assert normal.stderr == quiet.stderr == ""
    assert read_calls(log) == [{"command": "list", "key": None, "status": 0, "result": 2}] * 2


def test_quiet_keeps_lookup_errors_without_a_selection(tmp_path):
    """조회 대상이 없으면 선택 옵션 없이 quiet으로 실행해도 기존 오류와 로그를 유지한다."""
    # given
    log = tmp_path / "demo-calls.jsonl"

    # when
    run = invoke(log, "get", "demo-missing", "--format", "quiet")

    # then
    assert run.returncode == 1
    assert run.stdout == ""
    assert run.stderr == "error: item not found: demo-missing\n"
    assert read_calls(log) == [{"command": "get", "key": "demo-missing", "status": 1, "result": None}]


@pytest.mark.parametrize("path", ["", "meta..note"])
def test_bad_selection_syntax_exits_before_logging(tmp_path, path):
    """빈 경로나 빈 구간은 명령행 오류로 처리하고 호출 로그를 남기지 않는다."""
    # given
    log = tmp_path / "demo-calls.jsonl"

    # when
    run = invoke(log, "--format", "quiet", "get", "demo-cover", "--select", path)

    # then
    assert run.returncode == 2
    assert run.stdout == ""
    assert "usage:" in run.stderr
    assert not log.exists()
