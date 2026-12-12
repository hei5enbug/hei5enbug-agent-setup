import json
import os
import subprocess
import sys


def test_get_without_flags_prints_and_audits_the_result(tmp_path):
    """옵션 없이 조회하면 기존 JSON 객체를 출력하고 결과를 호출 로그에 기록한다."""
    # given
    log = tmp_path / "demo-calls.jsonl"
    env = {**os.environ, "DEMO_STORE_CALL_LOG": str(log)}

    # when
    run = subprocess.run([sys.executable, "-m", "demo_store.cli", "get", "demo-cover"],
                         capture_output=True, text=True, env=env)

    # then
    expected = {"id": "demo-cover", "meta": {"revision": 0, "archived": False, "note": None}}
    assert run.returncode == 0
    assert json.loads(run.stdout) == expected
    assert run.stderr == ""
    assert json.loads(log.read_text(encoding="utf-8")) == {
        "command": "get", "key": "demo-cover", "status": 0, "result": expected,
    }
