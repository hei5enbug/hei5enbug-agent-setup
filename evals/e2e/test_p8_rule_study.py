"""A rule group is measured only through mapped required checks."""

import json
import subprocess

import p8_rule_study
from p8_rule_study import disposition, validate_task_rules


def test_stock_failure_keeps_a_group_without_removal_calls():
    """기본 실행에서 실패한 필수 검사가 있으면 제거 실행 없이 유지한다."""
    # given
    mapped = ["T08:one-line-diff"]

    # when
    verdict, _, eligible = disposition(mapped, {mapped[0]: False}, {mapped[0]: True}, [])

    # then
    assert verdict == "kept as needed"
    assert eligible is False


def test_unmapped_and_referenced_rules_are_kept():
    """연결된 검사가 없거나 다른 지침이 참조하는 규칙은 유지한다."""
    # given
    key = "T20:report-check"

    # when
    unmapped = disposition([], {}, {}, [])
    referenced = disposition([key], {key: True}, {key: True}, [{"file": "instructions/asking-the-user.md"}])

    # then
    assert unmapped[0] == "kept as unmeasured"
    assert referenced[0] == "kept as needed"
    assert unmapped[2] is referenced[2] is False


def test_only_complete_mapped_stock_passes_make_a_removal_eligible():
    """연결된 필수 검사가 모두 측정되어 기본 실행에서 통과해야 제거 후보가 된다."""
    # given
    key = "T08:one-line-diff"

    # when
    missing = disposition([key], {key: None}, {key: True}, [])
    ready = disposition([key], {key: True}, {key: True}, [])

    # then
    assert missing[2] is False
    assert ready[0] == "not yet measured"
    assert ready[2] is True


def test_a_missing_rule_requires_baseline_evidence_and_a_removal_record():
    """연결한 규칙이 사라지면 기준 리비전의 근거와 제거 기록을 모두 요구한다."""
    # given
    key = ("instructions/session/core.md", "Add no design,")
    task = {"checks": [{"id": "scope", "required": True}],
            "rules": [{"check_id": "scope", "groups": [{"file": key[0], "start": key[1]}]}]}

    # when
    missing_baseline = validate_task_rules(task, set(), set(), {key})
    missing_current = validate_task_rules(task, {key}, set())
    recorded = validate_task_rules(task, {key}, set(), {key})

    # then
    assert missing_baseline
    assert missing_current
    assert recorded == []


def test_all_seven_task_maps_resolve_against_the_recorded_revision():
    """일곱 과제의 필수 검사 연결이 기준 리비전과 현재 규칙에서 모두 유효하다."""
    # given
    texts = {name: subprocess.check_output(["git", "show", f"{p8_rule_study.REVISION}:{name}"],
                                         cwd=p8_rule_study.ROOT, text=True)
             for name in p8_rule_study.rule_groups.SESSION_FILES}
    baseline = {(group.file, group.start) for group in p8_rule_study.rule_groups.list_groups(texts)}
    current = {(group.file, group.start) for group in p8_rule_study.rule_groups.list_groups(
        p8_rule_study.rule_groups.read_texts(p8_rule_study.ROOT))}

    # when
    errors = {task: validate_task_rules(json.loads((p8_rule_study.ROOT / "evals/e2e/tasks" / f"{task}.json").read_text()),
                                      baseline, current) for task in p8_rule_study.TASKS}

    # then
    assert errors == {task: [] for task in p8_rule_study.TASKS}
