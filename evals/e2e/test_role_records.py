"""Checks for importing measured Codex role results without relaxing campaign caps."""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import records, role_records


def test_explicit_model_comparison_accepts_astra_without_changing_the_campaign_cap():
    """명시한 모델 비교 기록만 Astra 결과를 허용한다."""
    # given
    run = {
        "case": "reviewer:M05", "variant": "astra-high", "host": "codex",
        "models": {"reviewer": {"model": "gpt-6.2-astra", "effort": "high"}},
        "checks": {"planted-problem": True}, "cost_usd": 0.1, "wall_seconds": 20,
    }
    record = {
        "issue": 166, "cases": [run["case"]], "variants": {run["variant"]: {"revision": "01dead85"}},
        "runs": [run], "verdicts": [{"case": run["case"], "verdict": "pass", "step": "semantic grading"}],
        "comparison": {"kind": "codex-model-choice", "models": ["gpt-6.2-astra"]},
    }

    # when
    comparison_problems = records.validate_record(record)
    del record["comparison"]
    ordinary_problems = records.validate_record(record)

    # then
    assert comparison_problems == []
    assert ordinary_problems
    assert "gpt-6.2-astra" not in records.ALLOWED_MODELS


def test_unknown_model_cannot_enter_through_comparison_metadata():
    """알 수 없는 모델은 비교 메타데이터로 허용할 수 없다."""
    # given
    record = {"issue": 166, "cases": ["M05"], "variants": {"demo": {"revision": "01dead85"}},
              "runs": [], "verdicts": [],
              "comparison": {"kind": "codex-model-choice", "models": ["gpt-fictional"]}}

    # when
    problems = records.validate_record(record)

    # then
    assert any("comparison" in problem for problem in problems)


def test_rule_study_metadata_keeps_the_campaign_model_cap():
    """규칙 연구 메타데이터는 캠페인의 모델 상한을 넓히지 않는다."""
    # given
    run = {"case": "T08", "variant": "demo", "host": "codex",
           "models": {"main": {"model": "gpt-6.1-sol", "effort": "high"}},
           "checks": {"one-line-diff": True}, "cost_usd": 0.01, "wall_seconds": 10}
    record = {"issue": 101, "cases": ["T08"], "variants": {"demo": {"revision": "01dead85"}},
              "runs": [run], "verdicts": [{"case": "T08", "verdict": "pass", "step": "required checks"}],
              "comparison": {"kind": "codex-rule-study", "groups": [
                  {"slug": "core-add-no-design", "bytes": 75, "mapped_checks": ["T08:one-line-diff"],
                   "verdict": "kept as needed"}]}}

    # when
    ordinary = records.validate_record(record)
    run["models"]["main"]["model"] = "gpt-6.2-astra"
    expanded = records.validate_record(record)

    # then
    assert ordinary == []
    assert any("outside the allowed models" in problem for problem in expanded)


def test_imported_verdicts_use_fixed_high_choices_instead_of_case_escalations(tmp_path, monkeypatch):
    """공개 판정은 사례별 재시도 대신 고정 high 승자와 미결정을 표시한다."""
    # given
    rows = []
    for role, case, model, effort, passed, cost in (
        ("reviewer", "hard", "gpt-6.1-terra", "high", False, 0.01),
        ("reviewer", "hard", "gpt-6.1-terra", "xhigh", True, 0.02),
        ("reviewer", "hard", "gpt-6.2-astra", "high", True, 0.20),
        ("reviewer", "easy", "gpt-6.1-terra", "high", True, 0.01),
        ("reviewer", "easy", "gpt-6.2-astra", "high", True, 0.20),
        ("worker", "hard", "gpt-6.1-terra", "high", False, 0.01),
        ("worker", "hard", "gpt-6.1-terra", "xhigh", True, 0.02),
    ):
        rows.append(dict(role=role, case=case, model=model, effort=effort, passed=passed,
                         cost_usd=cost, wall_seconds=10, rep=1))
    folder = tmp_path / "results"
    folder.mkdir()
    for index, row in enumerate(rows):
        (folder / f"{index}.json").write_text(json.dumps(row))
    specs = {
        "reviewer": {"cases": ["hard", "easy"], "models": ["gpt-6.1-terra", "gpt-6.2-astra"],
                     "efforts": ["high", "xhigh"], "discriminating_only": True},
        "worker": {"cases": ["hard"], "models": ["gpt-6.1-terra"], "efforts": ["high", "xhigh"]},
    }
    (tmp_path / "comparison.json").write_text(json.dumps({"role_specs": specs}))
    monkeypatch.setattr(role_records, "verified_result", lambda path: json.loads(path.read_text()))

    # when
    record = role_records.record_results(tmp_path, 166, "01dead85")

    # then
    verdicts = {row["case"]: row for row in record["verdicts"]}
    assert verdicts["reviewer:hard"]["verdict"] == "pass"
    assert "gpt-6.2-astra" in verdicts["reviewer:hard"]["step"]
    assert "fixed-high" in verdicts["reviewer:hard"]["step"]
    assert verdicts["worker:hard"]["verdict"] == "not measured"
    assert "No fully measured fixed-high candidate" in verdicts["worker:hard"]["step"]
    assert verdicts["reviewer:easy"]["verdict"] == "not measured"
    assert "excluded" in verdicts["reviewer:easy"]["step"]
    assert record["comparison"]["decisions"]["reviewer"]["winner"] == "gpt-6.1-terra"
    assert record["comparison"]["decisions"]["worker"]["winner"] == "gpt-6.1-terra"
    assert records.validate_record(record) == []


def test_semantic_grader_logs_its_usage_separately(tmp_path, monkeypatch):
    """의미 판정의 비용과 시간이 후보 실행과 별도로 보존된다."""
    # given
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gpt-roles"))
    import gr_judge
    output = {"modelUsage": {gr_judge.MODEL: {"inputTokens": 1000, "outputTokens": 20}},
              "result": '{"matches":true}'}
    monkeypatch.setenv("GR_JUDGE_LOG", str(tmp_path / "usage.jsonl"))
    monkeypatch.setattr(gr_judge.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, json.dumps(output), ""))

    # when
    verdict = gr_judge.judge("same defect", "same defect and consequence")
    usage = json.loads((tmp_path / "usage.jsonl").read_text())

    # then
    assert verdict is True
    assert usage["cost_usd"] == 0.00011
    assert usage["wall_seconds"] >= 0


def test_semantic_grader_prices_one_hour_cache_writes():
    """한 시간 캐시 쓰기는 해당 정가로 계산한다."""
    # given
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gpt-roles"))
    import gr_judge
    tokens = {"cacheCreationInputTokens": 1000, "cacheCreationEphemeral5mInputTokens": 0,
              "cacheCreationEphemeral1hInputTokens": 1000}

    # when
    cost = gr_judge.usage_cost(tokens)

    # then
    assert cost == 0.0002


def test_met_conditions_use_a_behavior_claim_instead_of_a_defect_finding(monkeypatch):
    """충족한 조건은 결함이 아닌 동작의 근거로 판정한다."""
    # given
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gpt-roles"))
    import gr_judge
    seen = {}
    def judge(prompt):
        seen.update(json.loads(prompt.splitlines()[-1]))
        return True
    monkeypatch.setattr(gr_judge, "run_judgment", judge)

    # when
    verdict = gr_judge.judge_condition("Queued work is excluded", "Only running rows are added at inventory.py:25")

    # then
    assert verdict is True
    assert set(seen) == {"expected_condition", "report"}
