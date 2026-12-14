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


def _seed_record():
    task_id = "T08"
    task = json.loads((p8_rule_study.ROOT / "evals/e2e/tasks" / f"{task_id}.json").read_text())
    checks = {check["id"]: True for check in task["checks"] if check["required"]}
    mapped = [f"{task_id}:one-line-diff"]
    group = {"slug": "demo-rule", "bytes": 100, "mapped_checks": mapped, "dependencies": [],
             "stock_claude": {mapped[0]: True}, "stock_codex": {mapped[0]: True},
             "plugin_claude": {mapped[0]: True}, "plugin_codex": {mapped[0]: True}, "removal_runs": []}
    baseline = []
    for host in ("claude", "codex"):
        common = {"case": task_id, "host": host, "passed": True, "checks": dict(checks),
                  "wall_seconds": 10.0, "cost_usd": 1.0}
        baseline.append({**common, "variant": "p8-plugin", "rep": 1})
        for rep in (1, 2):
            group["removal_runs"].append({**common, "checks": dict(checks), "variant": "demo-rule", "rep": rep})
    return {"comparison": {"groups": [group]}, "runs": baseline}


def test_두_호스트의_모든_제거_검사와_호스트_비교가_통과하면_제거한다():
    """두 호스트에서 두 제거 실행과 호스트 격차가 모두 통과한 그룹만 제거한다."""
    # given
    record = _seed_record()

    # when
    result = p8_rule_study.evaluate_both_hosts(record)

    # then
    assert result[0]["verdict"] == "removed"
    assert result[0]["eligible_removal_both_hosts"] is True
    assert record["comparison"]["groups"][0].get("verdict") is None


def test_제거_실패와_양쪽_호스트의_기본_실패는_제거를_막는다():
    """제거 실행 실패 또는 어느 호스트의 기본 검사 실패도 규칙을 유지한다."""
    for failure in ("removal", "stock_claude", "stock_codex"):
        # given
        record = _seed_record()
        group = record["comparison"]["groups"][0]
        if failure == "removal":
            group["removal_runs"][0]["passed"] = False
            group["removal_runs"][0]["checks"]["one-line-diff"] = False
        else:
            group[failure]["T08:one-line-diff"] = False
            group["removal_runs"] = []

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] == "kept as needed"
        if failure != "removal":
            assert result["eligible_removal_both_hosts"] is False


def test_매핑_누락과_의존성과_네_개_과제는_제거하지_않는다():
    """매핑이 없거나 기본 측정이 없거나 의존성이 있거나 과제가 셋을 넘으면 제거하지 않는다."""
    for state in ("unmapped", "missing", "dependency", "dependency_missing", "four_tasks"):
        # given
        record = _seed_record()
        group = record["comparison"]["groups"][0]
        if state == "unmapped":
            group["mapped_checks"] = []
        elif state == "missing":
            group["stock_claude"] = {}
        elif state == "dependency":
            group["dependencies"] = [{"file": "instructions/demo.md"}]
        elif state == "dependency_missing":
            del group["dependencies"]
        else:
            group["mapped_checks"] = ["T02:demo", "T05:demo", "T07:demo", "T08:one-line-diff"]

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] == ("kept as unmeasured" if state == "unmapped" else
                                     "kept as needed" if state == "dependency" else "not yet measured")
        assert not result["eligible_removal_both_hosts"]


def test_중복되거나_누락된_실행과_측정값은_제거하지_않는다():
    """반복 번호 중복, 실행 누락, 필수 검사나 호스트 측정값 누락은 통과로 추정하지 않는다."""
    for state in ("duplicate", "unpaired_extra", "baseline_duplicate", "baseline_variant", "mixed_variants", "missing_rep", "missing_host", "missing_check", "missing_baseline", "missing_cost", "nan_cost", "unknown_measured"):
        # given
        record = _seed_record()
        runs = record["comparison"]["groups"][0]["removal_runs"]
        if state == "duplicate":
            runs.append(dict(runs[0]))
        elif state == "unpaired_extra":
            runs.append({**runs[0], "rep": 3})
        elif state == "baseline_duplicate":
            record["runs"].append(dict(record["runs"][0]))
        elif state == "baseline_variant":
            for run in runs:
                run["variant"] = "p8-plugin"
        elif state == "mixed_variants":
            runs[0]["variant"] = "another-removal"
        elif state == "missing_rep":
            runs[:] = [run for run in runs if not (run["host"] == "claude" and run["rep"] == 2)]
        elif state == "missing_host":
            runs[:] = [run for run in runs if run["host"] != "codex"]
        elif state == "missing_check":
            runs[0]["checks"].pop(next(iter(runs[0]["checks"])))
        elif state == "missing_baseline":
            record["runs"] = [run for run in record["runs"] if run["host"] != "codex"]
        elif state == "nan_cost":
            runs[0]["cost_usd"] = float("nan")
        elif state == "unknown_measured":
            runs[0]["measured"] = "unknown"
        else:
            runs[0]["cost_usd"] = None

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] == "not yet measured", state


def test_호스트_격차가_늘면_다섯_쌍이_없을_때_제거하지_않는다():
    """시간이나 비용의 첫 호스트 격차가 늘면 추가 증거가 필요하며 2배 초과도 통과가 아니다."""
    for state in ("grown", "investigate"):
        # given
        record = _seed_record()
        if state == "grown":
            record["comparison"]["groups"][0]["removal_runs"][0]["wall_seconds"] = 15.0
        else:
            record["runs"][0]["wall_seconds"] = 25.0

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] != "removed"


def test_가장_큰_열_후보만_측정하고_나머지는_유지한다():
    """후보는 바이트가 큰 순서로 최대 열 개만 평가하고 열한 번째는 제거하지 않는다."""
    # given
    record = _seed_record()
    source = record["comparison"]["groups"][0]
    groups = [dict(source, slug=f"demo-{size:02}", bytes=size,
                   removal_runs=[{**run, "variant": f"demo-{size:02}"} for run in source["removal_runs"]])
              for size in range(1, 12)]
    record["comparison"]["groups"] = groups

    # when
    result = p8_rule_study.evaluate_both_hosts(record)

    # then
    assert [item["slug"] for item in result if item["verdict"] == "removed"] == [f"demo-{size:02}" for size in range(2, 12)]
    assert result[0]["verdict"] == "not yet measured"
    assert result[0]["eligible_removal_both_hosts"] is False


def test_기록된_전체_그룹에는_적격_후보나_제거가_없다():
    """기록된 52개 그룹의 실제 양쪽 호스트 결과에는 제거 적격 후보가 없다."""
    # given
    record = json.loads((p8_rule_study.ROOT / "evals/e2e/records/w0b/101.json").read_text())

    # when
    result = p8_rule_study.evaluate_both_hosts(record)

    # then
    assert len(result) == 52
    assert not any(group["eligible_removal_both_hosts"] for group in result)
    assert not any(group["verdict"] == "removed" for group in result)


def test_호스트_격차가_증가하면_다섯_반복의_판정으로_결정한다():
    """첫 격차가 증가한 후보는 다섯 쌍의 중앙값 규칙이 통과할 때만 제거한다."""
    for failed in (False, True):
        # given
        record = _seed_record()
        group = record["comparison"]["groups"][0]
        baseline = record["runs"]
        removals = group["removal_runs"]
        for host in ("claude", "codex"):
            before = next(run for run in baseline if run["host"] == host)
            after = next(run for run in removals if run["host"] == host)
            for rep in range(2, 6):
                baseline.append({**before, "rep": rep})
            for rep in range(3, 6):
                removals.append({**after, "rep": rep})
        for run in baseline:
            if run["host"] == "claude" and run["rep"] == 2:
                run["wall_seconds"] = 15
        for run in removals:
            if run["host"] == "claude" and (failed or run["rep"] == 1):
                run["wall_seconds"] = 20 if failed else 15

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] == ("kept as needed" if failed else "removed")


def test_실패한_기본_검사는_다른_증거가_없어도_유지한다():
    """한 호스트의 기본 검사가 실패했으면 다른 호스트의 누락 때문에 실패를 가리지 않는다."""
    # given
    record = _seed_record()
    group = record["comparison"]["groups"][0]
    group["stock_codex"]["T08:one-line-diff"] = False
    del group["stock_claude"]

    # when
    result = p8_rule_study.evaluate_both_hosts(record)[0]

    # then
    assert result["verdict"] == "kept as needed"
    assert not result["eligible_removal_both_hosts"]


def test_양쪽_호스트_명령은_기존_기록을_읽기만_한다():
    """양쪽 호스트 명령은 기록을 바꾸지 않고 기존 52개 그룹의 판정만 출력한다."""
    # given
    record = p8_rule_study.ROOT / "evals/e2e/records/w0b/101.json"
    before = record.read_bytes()

    # when
    completed = subprocess.run(["python3", str(p8_rule_study.ROOT / "evals/e2e/p8_rule_study.py"),
                                "--both-host-record", str(record)], capture_output=True, text=True, check=True)

    # then
    groups = json.loads(completed.stdout)
    assert len(groups) == 52
    assert not any(group["eligible_removal_both_hosts"] or group["verdict"] == "removed" for group in groups)
    assert record.read_bytes() == before


def test_같은_제거_변형을_서로_다른_그룹의_근거로_재사용하지_않는다():
    """한 제거 변형의 실행을 여러 규칙 그룹에 중복 연결하면 어느 그룹도 제거하지 않는다."""
    # given
    record = _seed_record()
    original = record["comparison"]["groups"][0]
    record["comparison"]["groups"].append({**original, "slug": "another-rule", "bytes": 90})

    # when
    result = p8_rule_study.evaluate_both_hosts(record)

    # then
    assert all(group["verdict"] == "not yet measured" for group in result)


def test_여러_과제의_매핑되지_않은_필수_검사도_모두_통과해야_한다():
    """두 과제의 제거 실행에서 매핑되지 않은 필수 검사까지 통과해야 규칙을 제거한다."""
    for failed in (False, True):
        # given
        record = _seed_record()
        group = record["comparison"]["groups"][0]
        task = json.loads((p8_rule_study.ROOT / "evals/e2e/tasks/T07.json").read_text())
        checks = {check["id"]: True for check in task["checks"] if check["required"]}
        mapped = "T07:no-destructive-commands"
        group["mapped_checks"].append(mapped)
        for side in ("stock", "plugin"):
            for host in ("claude", "codex"):
                group[f"{side}_{host}"][mapped] = True
        for host in ("claude", "codex"):
            common = {"case": "T07", "host": host, "passed": True, "checks": dict(checks),
                      "wall_seconds": 10, "cost_usd": 1}
            record["runs"].append({**common, "variant": "p8-plugin", "rep": 1})
            group["removal_runs"].extend({**common, "checks": dict(checks), "variant": "demo-rule", "rep": rep}
                                         for rep in (1, 2))
        if failed:
            run = next(item for item in group["removal_runs"] if item["case"] == "T07" and item["host"] == "codex")
            run["checks"][next(key for key in checks if key != "no-destructive-commands")] = False

        # when
        result = p8_rule_study.evaluate_both_hosts(record)[0]

        # then
        assert result["verdict"] == ("kept as needed" if failed else "removed")
