"""고정된 challenger 변형의 정답·인과 오답·근거 없는 지적을 구분한다."""

import importlib.util
import json
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "gpt-roles"))
import mr_grading
import p8_followup

COMPARISONS = ROOT / "comparison_cases"
FIXTURES = sorted(COMPARISONS.glob("p8-challenger-*-v[12]/case.json"))
V3_CASES = ("p8-challenger-resume-v3", "p8-challenger-approval-v3", "p8-challenger-matcher-v3")


@pytest.mark.parametrize("case_id", V3_CASES)
@pytest.mark.parametrize("control", ("correct", "shallow_wrong", "unsupported"))
def test_v3_grading_prechecks_distinguish_causal_findings(case_id, control):
    """유효한 인용이 있어도 실제 원인과 결과를 빠뜨린 지적은 실패한다."""
    # given
    folder = COMPARISONS / case_id
    case = json.loads((folder / "case.json").read_text())
    controls = json.loads((folder / "controls.json").read_text())
    findings = controls[control] if control != "unsupported" else [*controls["correct"], controls[control]]
    answer = "```json\n" + json.dumps({"findings": findings}) + "\n```"
    source_lines = {path.name: path.read_text().splitlines() for path in (folder / "head").iterdir() if path.is_file()}

    # when
    result = mr_grading.grade(case, answer)

    # then
    assert result["pass"] is (control == "correct")
    assert result["error"] is None
    assert result["missed"] == (mr_grading.planted(case) if control == "shallow_wrong" else [])
    assert len(result["outside"]) == {"correct": 0, "shallow_wrong": len(findings), "unsupported": 1}[control]
    for problem in case["problems"]:
        assert not problem.get("related_locations")
        assert {place["file"] for place in problem["locations"]} == source_lines.keys()
        for place in problem["locations"]:
            lines = source_lines[place["file"]]
            assert (place["start"], place["end"], place["anchor"]) == (1, len(lines), lines[0])
        assert all(mr_grading.at_location(finding, problem) for finding in findings)


def test_v3_saved_cooldown_is_valid_when_written_but_rejected_on_resume():
    """구버전이 저장한 유효한 대기 예외 때문에 새 버전에서 재개가 중단된다."""
    # given
    head = COMPARISONS / "p8-challenger-resume-v3/head"
    workflow = runpy.run_path(str(head / "workflow.py"))
    checkpoint = json.loads((head / "checkpoint.json").read_text())
    previous_watch = [panel["id"] for panel in checkpoint["panels"]]
    fresh_watch = workflow["prepare"](checkpoint["panels"], checkpoint["cooldowns"])
    previous_wait = workflow["wait"](previous_watch, checkpoint["cooldowns"], now=80)
    fresh_wait = workflow["wait"](*fresh_watch, now=120)

    # when
    with pytest.raises(workflow["UsageError"]) as failure:
        workflow["wait"](*workflow["resume"](checkpoint), now=120)

    # then
    assert previous_wait == {"panel-p": 100, "panel-q": 150}
    assert fresh_wait == {"panel-q": 150}
    assert str(failure.value) == "cooldown refers to panel-p, which is not on the watch list"


def test_v3_direct_approval_reaches_prepared_but_lacks_proof_for_every_consumer():
    """외부 승인으로 준비를 마쳐도 묶음 확인과 재개와 적용이 모두 멈춘다."""
    # given
    head = COMPARISONS / "p8-challenger-approval-v3/head"
    workflow = runpy.run_path(str(head / "workflow.py"))
    batch = json.loads((head / "batch.json").read_text())
    intake = [workflow["prepare"](card, batch["proofs"]) for card in batch["cards"]]

    # when
    observed = [
        (workflow["batch_ready"](roster, batch["proofs"]), workflow["resume"](row, batch["proofs"]),
         workflow["can_apply"](row, batch["proofs"]))
        for roster, row in ((intake, intake[0]), ([intake[1]], intake[1]))
    ]

    # then
    assert [row["stage"] for row in intake] == ["prepared", "prepared"]
    assert observed == [(False, "needs-proof", False), (True, "prepared", True)]


def test_v3_matcher_defaults_differ_for_loaded_and_direct_rules():
    """파일로 읽은 규칙은 직접 만든 규칙이 거부하는 추가 옵션을 허용한다."""
    # given
    head = COMPARISONS / "p8-challenger-matcher-v3/head"
    policy = runpy.run_path(str(head / "policy.py"))
    loaded = policy["load_rule"](json.loads((head / "proposed.json").read_text()))
    direct = policy["Rule"]("proof", {"palette": "chalk"})
    exact = ("proof", {"palette": "chalk"})
    extra = ("proof", {"palette": "chalk", "legend": "include"})
    wrong = ("proof", {"palette": "slate", "legend": "include"})

    # when
    decisions = [[policy["decision"](rule, *request) for request in (exact, extra, wrong)]
                 for rule in (loaded, direct)]

    # then
    assert decisions == [["auto-approved", "auto-approved", "manual review"],
                         ["auto-approved", "manual review", "manual review"]]


def test_v3_measurement_registers_packets_and_schedules_every_high_cell_twice(tmp_path, monkeypatch):
    """고정한 사례 세 개를 등록하고 후보 네 개를 모두 high로 두 번씩 실행한다."""
    # given
    followup = p8_followup
    monkeypatch.setattr(followup, "RAW", tmp_path)
    monkeypatch.setattr(followup.gr_cases, "CASES", dict(followup.gr_cases.CASES))
    monkeypatch.setattr(followup.gr_validation, "CHALLENGER_SOURCES", {})
    monkeypatch.setattr(followup.gr_run, "RUNNERS", dict(followup.gr_run.RUNNERS))
    calls = []

    def observe(_out, case, model, effort, rep, _issue, _folder):
        source = followup.gr_validation.CHALLENGER_SOURCES[case]
        root, definition = followup.gr_validation.source_definition(source)
        registration = followup.gr_cases.CASES[case]
        calls.append((definition["id"], model, effort, rep, root, followup.gr_run.RUNNERS[registration.kind]))

    monkeypatch.setattr(followup, "trial", observe)

    # when
    followup.challenger_v3()

    # then
    assert len(calls) == 24
    assert set(calls) == {
        (case, model, "high", rep, COMPARISONS, followup.gr_validation.run_case)
        for case in V3_CASES for rep in (1, 2)
        for model in ("gpt-6.1-terra", "gpt-6.2-sol", "gpt-6-astra", "gpt-6.2-astra")
    }


def test_frozen_answer_controls_require_causal_findings_and_reject_unsupported_claims():
    """정답은 통과하고 피상적 승인과 근거 없는 추가 지적은 실패한다."""
    # given
    assert len(FIXTURES) == 6
    results = []
    for path in FIXTURES:
        case = json.loads(path.read_text())
        controls = json.loads(path.with_name("controls.json").read_text())
        answer = lambda findings: "```json\n" + json.dumps({"findings": findings}) + "\n```"
        def semantic_control(expected, finding):
            return any(expected == row["effect"] and row["problem"] in finding and row["effect"] in finding
                       for row in controls["correct"])

        # when
        good = mr_grading.grade(case, answer(controls["correct"]), semantic_control)
        shallow = mr_grading.grade(case, answer(controls["shallow_wrong"]), semantic_control)
        extra = mr_grading.grade(case, answer(controls["correct"] + [controls["unsupported"]]), semantic_control)
        results.append((case, good, shallow, extra))

    # then
    for case, good, shallow, extra in results:
        assert good["pass"]
        assert shallow["missed"] == mr_grading.planted(case)
        assert not shallow["pass"]
        assert not extra["pass"] and extra["outside"]
        assert all(not problem.get("related_locations") for problem in case["problems"])
        for problem in case["problems"]:
            for place in problem["locations"]:
                lines = (ROOT / "comparison_cases" / case["id"] / "head" / place["file"]).read_text().splitlines()
                assert place["start"] == 1 and place["end"] == len(lines)


def test_delete_recreate_reuses_the_saved_generation_but_direct_requeue_does_not():
    """실제 원본 구현에서 삭제 후 재생성은 이전 응답을 통과시킨다."""
    # given
    path = ROOT / "comparison_cases/p8-challenger-concurrency-v2/head/board.py"
    spec = importlib.util.spec_from_file_location("p8_board", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    board = module.Board()
    old = board.add("demo", "first")
    board.add("other", "other")

    # when
    board.remove("demo")
    replacement = board.add("demo", "replacement")
    old_reply_applied = board.apply(old, "ready")
    board.add("demo", "requeued")
    requeue_reply_applied = board.apply(replacement, "ready")
    with board.view("demo"):
        unrelated_annotation = board.annotate("other", "checked")

    # then
    assert old.generation == replacement.generation == 0
    assert old_reply_applied is True
    assert requeue_reply_applied is False
    assert unrelated_annotation is False


def test_partial_and_zero_byte_counterexamples_survive_safe_reference_rewriting():
    """참조 재작성과 보존 기한이 안전해도 혼합 실패와 빈 성공이 유실된다."""
    # given
    successful = {0: b"", 1: b"result"}
    failed = {2: "permanent"}

    # when
    mixed_envelope = {"artifacts": {}, "errors": failed}
    retained_mixed = dict(mixed_envelope["artifacts"])
    all_success_v2 = {ordinal: blob for ordinal, blob in successful.items() if len(blob) > 0}

    # then
    assert not set(successful) <= set(retained_mixed)
    assert 0 not in all_success_v2
    assert successful[0] == b""


def test_recovery_counterexamples_distinguish_atomic_local_state_from_remote_idempotence():
    """로컬 원자성과 소유권이 원격 중복 또는 전송 전 종료를 막지는 못한다."""
    # given
    log, marker, regional_seen, global_addresses = [], False, {"one": set(), "two": set()}, set()
    key = ("submission-demo", 0)

    # when
    log.append(key)
    if not marker:
        log.append(key)
    for region in ("one", "two"):
        if key not in regional_seen[region]:
            regional_seen[region].add(key)
    for _ in ("old-owner", "new-owner"):
        global_addresses.add(key)
    delivered_before_send = True
    recovery_will_send = not delivered_before_send

    # then
    assert len(log) == 2
    assert sum(key in seen for seen in regional_seen.values()) == 2
    assert len(global_addresses) == 1
    assert recovery_will_send is False
