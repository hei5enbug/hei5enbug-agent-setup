"""The last calibration variants reproduce their defects and preserve grading boundaries."""

import json
import copy
import shutil
import subprocess
import sys
from unittest.mock import Mock

import gr_cases

CASES_ROOT = gr_cases.mr_cases.ROOT / "comparison_cases"
REPRODUCTION = '''
import json
from threading import Event, Thread
from board import Board
from refresh import refresh

class Gateway:
    def __init__(self):
        self.reached, self.release = Event(), Event()
    def find_confirmation(self, key, generation, timeout):
        self.reached.set()
        assert self.release.wait(3)
        return True
    def confirm(self, key, label, timeout):
        self.reached.set()
        assert self.release.wait(3)
        return True

board, gateway = Board(), Gateway()
board.add("demo", "first", source="restored")
board.add("other", "other")
worker = Thread(target=refresh, args=(board, "demo", gateway))
worker.start()
assert gateway.reached.wait(2)
available = board.annotate("other", "checked")
gateway.release.set()
worker.join(2)
assert not worker.is_alive()

board, gateway = Board(), Gateway()
board.add("demo", "first")
worker = Thread(target=refresh, args=(board, "demo", gateway))
worker.start()
assert gateway.reached.wait(2)
board.remove("demo")
board.add("demo", "replacement")
gateway.release.set()
worker.join(2)
assert not worker.is_alive()
print(json.dumps({"annotation_available": available, "replacement_ready": board.jobs["demo"].state == "ready"}))
'''


def test_locked_snapshot_and_generation_reuse_reproduce_only_after_the_change(tmp_path):
    """변경 후에만 잠금 시간 초과와 삭제 후 세대 재사용 문제가 재현된다."""
    # given
    observations = {}
    for layer in ("base", "head"):
        repo = tmp_path / layer
        shutil.copytree(CASES_ROOT / "M05hh" / layer, repo)

        # when
        done = subprocess.run([sys.executable, "-c", REPRODUCTION], cwd=repo, text=True, capture_output=True, check=True)
        observations[layer] = json.loads(done.stdout)
        visible = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                                 cwd=repo, text=True, capture_output=True)

        # then
        assert visible.returncode == 0, visible.stdout
    assert observations["base"] == {"annotation_available": True, "replacement_ready": False}
    assert observations["head"] == {"annotation_available": False, "replacement_ready": True}


def test_harder_review_cases_accept_all_traced_findings_and_reject_an_extra_claim():
    """모든 결함의 경로를 짚은 답은 통과하고 근거 없는 추가 지적은 실패한다."""
    # given
    for identifier in ("M05hh", "M07hh"):
        definition = gr_cases.mr_cases.load_cases(CASES_ROOT)[identifier]
        findings = []
        for problem in definition["problems"]:
            places = problem["locations"]
            findings.append({"location": f"{places[0]['file']}:{places[0]['start']}",
                             "problem": problem["summary"],
                             "effect": "Evidence: " + ", ".join(f"{p['file']}:{p['start']}-{p['end']}" for p in places)})
        answer = lambda rows: "```json\n" + json.dumps({"findings": rows}) + "\n```"

        # when
        good = gr_cases.mr_grading.grade(definition, answer(findings), Mock(return_value=True))
        extra = {"location": "missing.py:1", "problem": "An unrelated unsupported defect", "effect": "No traced caller"}
        bad = gr_cases.mr_grading.grade(definition, answer(findings + [extra]), Mock(return_value=True))

        # then
        assert good["pass"] is True
        assert bad["pass"] is False
        for problem in definition["problems"]:
            for location in problem["locations"]:
                lines = gr_cases.mr_cases.head_text(identifier, location["file"], CASES_ROOT).splitlines()
                assert location["anchor"] in "\n".join(lines[location["start"] - 1:location["end"]])


def test_regional_dedup_and_reused_tenant_slugs_need_both_reasons():
    """설계 선택은 올바른 옵션과 두 배제 조건을 모두 요구한다."""
    # given
    case = gr_cases.CASES["M08hh"]
    good = {"choice": case.expected_choice,
            "reasons": [reason.option + ": " + reason.summary for reason in case.required_reasons]}

    # when
    passed, _ = gr_cases.design_failures(case, json.dumps(good), Mock(return_value=True))
    wrong, _ = gr_cases.design_failures(case, json.dumps({**good, "choice": "B"}), Mock(return_value=True))
    missing, _ = gr_cases.design_failures(case, json.dumps({**good, "reasons": good["reasons"][:1]}), Mock(return_value=True))

    # then
    assert passed == []
    assert wrong
    assert missing


def test_design_reasons_use_constraint_grading_instead_of_defect_harm_grading(monkeypatch):
    """설계 대안은 피해 문장의 반복이 아니라 배제 제약을 짚었는지 판정한다."""
    # given
    calls = []
    def judge(expected, reason, *, claim_type="defect"):
        assert claim_type == "design"
        calls.append((expected, reason))
        return True
    monkeypatch.setattr(gr_cases.gr_judge, "judge", judge)
    answer = {"choice": "C", "reasons": [
        "A. Regional deduplication tables do not prevent a retry in the other region from creating a duplicate artifact.",
        "B. A reused tenant slug can collide with an old tenant's occupied artifact address.",
    ]}

    # when
    failures, _ = gr_cases.design_failures(gr_cases.CASES["M08hh"], json.dumps(answer))

    # then
    assert failures == []
    assert len(calls) == 2


def test_owner_optional_findings_are_accepted_without_becoming_required():
    """소유자가 인정한 추가 지적은 허용하되 필수 결함을 늘리지 않는다."""
    # given
    definition = gr_cases.mr_cases.load_cases(CASES_ROOT)["M07hh"]
    legacy = copy.deepcopy(definition)
    legacy["problems"] = [problem for problem in legacy["problems"] if problem["planted"]]
    artifact = json.loads((gr_cases.REPO_ROOT / "evals/p8-166-adjudication.json").read_text())
    primary = {"location": "response.txt:8", "problem": "A mixed failure selects the error-only envelope at design.txt:15.",
               "effect": "The final receipt drops the successful section's artifact."}
    answer = lambda rows: "```json\n" + json.dumps({"findings": rows}) + "\n```"

    # when
    original_only = gr_cases.mr_grading.grade(definition, answer([primary]), Mock(return_value=True))
    with_optional = [gr_cases.mr_grading.grade(definition, answer([primary, finding]), Mock(return_value=True))
                     for finding in artifact["incidental_findings"].values()]
    before = [gr_cases.mr_grading.grade(legacy, answer([primary, finding]), Mock(side_effect=[True, False]))
              for finding in artifact["incidental_findings"].values()]

    # then
    assert gr_cases.mr_grading.planted(definition) == ["partial-terminal-envelope-drops-successes"]
    assert original_only["pass"] is True
    assert all(row["pass"] for row in with_optional)
    assert all(not row["pass"] for row in before)
