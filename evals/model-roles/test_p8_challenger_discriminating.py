"""고정된 challenger 변형의 정답·인과 오답·근거 없는 지적을 구분한다."""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import mr_grading

FIXTURES = sorted((ROOT / "comparison_cases").glob("p8-challenger-*/case.json"))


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
