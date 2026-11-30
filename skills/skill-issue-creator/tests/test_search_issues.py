"""검색어별 결과와 검색 실패를 한 번의 GitHub 조회 결과로 구분해 보고하는지 검사한다."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "search_issues.py"
GH_STUB = """#!/usr/bin/env python3
import json
import sys
from pathlib import Path

arguments = sys.argv[1:]
with Path("calls.jsonl").open("a", encoding="utf-8") as log:
    print(json.dumps(arguments), file=log)
response = json.loads(Path("responses.json").read_text(encoding="utf-8"))
status, output = response[arguments[arguments.index("--search") + 1]]
print(output)
sys.exit(status)
"""


@pytest.fixture
def recorded_gh(tmp_path):
    gh = tmp_path / "gh"
    gh.write_text(GH_STUB, encoding="utf-8")
    gh.chmod(0o700)
    env = {**os.environ, "PATH": os.pathsep.join([str(tmp_path), os.environ["PATH"]])}

    def run(responses, *queries):
        (tmp_path / "responses.json").write_text(json.dumps(responses), encoding="utf-8")
        query_args = [argument for query in queries for argument in ("--query", query)]
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--repo", "demo-org/demo-plugin", *query_args],
            cwd=tmp_path, env=env, text=True, capture_output=True, check=False,
        )
        log = tmp_path / "calls.jsonl"
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return result, calls

    return run


def test_keeps_open_closed_and_empty_results_by_query(recorded_gh):
    """검색어마다 열린 이슈, 닫힌 이슈, 일치 항목이 없는 결과를 그대로 돌려준다."""
    # given
    opened = {"number": 12, "state": "OPEN", "title": "Omit empty team sections"}
    closed = {"number": 7, "state": "CLOSED", "title": "Keep section order"}
    responses = {
        "empty team": (0, json.dumps([opened])),
        "section order": (0, json.dumps([closed])),
        "overview template": (0, "[]"),
    }

    # when
    result, calls = recorded_gh(responses, *responses)

    # then
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "status": "complete",
        "searches": [
            {"query": "empty team", "issues": [opened]},
            {"query": "section order", "issues": [closed]},
            {"query": "overview template", "issues": []},
        ],
    }
    assert [call[call.index("--search") + 1] for call in calls] == list(responses)
    assert all(call[:6] == ["issue", "list", "--repo", "demo-org/demo-plugin", "--state", "all"] for call in calls)


@pytest.mark.parametrize("response", [(1, ""), (0, "not JSON"), (0, "{}"), (0, "[{}]")])
def test_failure_does_not_look_like_no_match(recorded_gh, response):
    """일부 검색이 실패하면 전체 검색을 미확인으로 표시하고 성공한 결과를 보존한다."""
    # given
    responses = {"empty section": response, "weekly overview": (0, "[]")}

    # when
    result, _ = recorded_gh(responses, *responses)

    # then
    assert result.returncode == 3
    outcome = json.loads(result.stdout)
    assert outcome["status"] == "unverified"
    assert outcome["searches"][0]["query"] == "empty section"
    assert outcome["searches"][0]["problem"]
    assert "issues" not in outcome["searches"][0]
    assert outcome["searches"][1] == {"query": "weekly overview", "issues": []}


@pytest.mark.parametrize("queries", [("demo",), ("demo", " "), ("demo", "Demo"), ("a", "b", "c", "d")])
def test_invalid_query_set_makes_no_tracker_call(recorded_gh, queries):
    """서로 다른 유효한 검색어가 두세 개가 아니면 추적기를 호출하지 않고 사용법 오류를 반환한다."""
    # given
    responses = {}

    # when
    result, calls = recorded_gh(responses, *queries)

    # then
    assert result.returncode == 2
    assert not calls
