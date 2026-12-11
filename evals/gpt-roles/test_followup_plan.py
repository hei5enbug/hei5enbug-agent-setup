"""Freeze inputs before comparison and escalate only an observed failure."""

import json

import pytest

import p8_followup as followup


def prepare(tmp_path, monkeypatch):
    monkeypatch.setattr(followup, "RAW", tmp_path)
    monkeypatch.setattr(followup, "fingerprint", lambda case: "fixed")
    monkeypatch.setattr(followup, "record", lambda *args: None)
    for case in followup.LAST_CALIBRATION:
        path = followup.gr_core.result_path(tmp_path / "166-final-calibration", followup.gr_cases.CASES[case].role,
                                           case, "gpt-6.1-terra", "high", 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    source = tmp_path / "166"
    source.mkdir()
    (source / "comparison.json").write_text(json.dumps({"role_specs": {"worker": {"cases": ["W4"]}}}))


def test_only_discriminating_cases_repeat_and_only_failing_models_escalate(tmp_path, monkeypatch):
    """후보를 가르는 사례만 반복하고 실패한 모델만 노력을 높인다."""
    # given
    prepare(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(followup.p8_run, "place", lambda name: None)
    def plugin_copy(folder, ref):
        target = folder / "scripts/role_runner.py"
        target.parent.mkdir(parents=True)
        target.touch()
    monkeypatch.setattr(followup.gr_core, "plugin_copy", plugin_copy)
    def execute(case, model, out, rep, plugin, effort):
        calls.append((case, model, effort, rep))
        row = {"role": followup.gr_cases.CASES[case].role, "case": case, "model": model, "effort": effort,
               "rep": rep, "passed": not (case == "M05hh" and model == "gpt-6.1-terra" and effort == "high"),
               "failures": [], "cost_usd": 0.01, "wall_seconds": 1}
        followup.gr_core.write_result(out, row)
        return row
    monkeypatch.setattr(followup.gr_run, "execute", execute)
    monkeypatch.setattr(followup.p8_run, "rate_limit", lambda row: None)

    # when
    followup.hard()

    # then
    assert len(calls) == 22
    assert {case for case, _, _, rep in calls if rep == 2} == {"M05hh"}
    assert {(model, effort) for _, model, effort, _ in calls if effort != "high"} == {("gpt-6.1-terra", "xhigh")}
    assert all(effort != "max" for _, _, effort, _ in calls)


def test_changed_frozen_inputs_stop_before_a_model_call(tmp_path, monkeypatch):
    """고정한 입력이 바뀌면 모델 호출 전에 중단한다."""
    # given
    prepare(tmp_path, monkeypatch)
    out = tmp_path / "166-final"
    out.mkdir()
    (out / "comparison.json").write_text(json.dumps({"frozen_case_hashes": {"M05hh": "different"}}))
    called = []
    monkeypatch.setattr(followup, "trial", lambda *args: called.append(args))

    # when
    with pytest.raises(followup.gr_run.CaseError):
        followup.hard()

    # then
    assert called == []
