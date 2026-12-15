"""Apply the efficiency rule to fixed cases and observed effort escalation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gpt-roles"))
from gr_decide import role_decision


def select(rows: list[dict], specs: dict) -> dict:
    decisions = {}
    for role, spec in specs.items():
        cases, models = spec["cases"], spec["models"]
        if spec.get("adjudication_pending"):
            decisions[role] = {"status": "not decided", "reason": "Owner adjudication is pending for " + ", ".join(spec["adjudication_pending"]),
                               "pending_cases": spec["adjudication_pending"]}
            continue
        candidates, table, missing = {}, {}, []
        indexed = {(row["case"], row["model"], row["effort"], row["rep"]): row
                   for row in rows if row["role"] == role}
        retained = list(cases)
        if spec.get("discriminating_only"):
            repetitions = {case: range(1, spec.get("repetitions", {}).get(case, 1) + 1) for case in cases}
            if any((case, model, "high", rep) not in indexed
                   for case in cases for model in models for rep in repetitions[case]):
                decisions[role] = {"status": "not decided", "reason": "The high-effort case matrix is incomplete"}
                continue
            retained = [
                case for case in cases
                if len({all(indexed[case, model, "high", rep]["passed"] for rep in repetitions[case])
                        for model in models}) > 1
            ]
        if not retained:
            decisions[role] = {"status": "not decided", "reason": "No frozen case separates the candidates",
                               "excluded_cases": cases}
            continue
        for model in models:
            cells, outcomes = {}, {}
            efforts = spec.get("model_efforts", {}).get(model, spec.get("efforts", ["high"]))
            for case in retained:
                required = spec.get("repetitions", {}).get(case, 1)
                attempts, accepted, incomplete = [], None, False
                for effort in efforts:
                    present = [indexed.get((case, model, effort, rep)) for rep in range(1, required + 1)]
                    if any(row is None for row in present):
                        incomplete = True
                        missing.append(f"{role}:{case}:{model}:{effort}")
                        break
                    attempts.extend(present)
                    if all(row["passed"] for row in present):
                        accepted = effort
                        break
                cost = sum(row["cost_usd"] + row.get("grader_cost_usd", 0) + row.get("earlier_cost_usd", 0)
                           for row in attempts) / required
                wall = sum(row.get("accepted_wall_seconds", row["wall_seconds"]) + row.get("earlier_wall_seconds", 0)
                           for row in attempts) / required
                cells[case] = {"passed": accepted is not None, "cost": cost / len(retained), "wall": wall}
                outcomes[case] = {"passed": accepted is not None, "effort": accepted, "incomplete": incomplete,
                                  "cost_complete": all(row.get("earlier_cost_complete", True) for row in attempts),
                                  "cost_per_repetition_usd": round(cost, 6),
                                  "wall_per_repetition_seconds": round(wall, 3)}
            table[model] = cells
            candidates[model] = outcomes
        if missing:
            decisions[role] = {"status": "not decided", "reason": "Required candidate trials are incomplete",
                               "missing": missing, "candidates": candidates}
            continue
        decision = role_decision(table, models, retained)
        if len(retained) < len(cases):
            decision["excluded_cases"] = [case for case in cases if case not in retained]
        uncertain = [model for model in decision.get("totals", {})
                     if not all(cell["cost_complete"] for cell in candidates[model].values())]
        if uncertain:
            decision.update(status="not decided", winner=None,
                            reason="A retained candidate has incomplete earlier usage evidence",
                            incomplete_cost_candidates=uncertain)
        decisions[role] = {**decision, "cases": retained, "candidates": candidates,
                           "cost_unit": "USD per passing case, including earlier failed efforts and grading",
                           "time_unit": "Seconds per accepted repetition, including earlier failed efforts and grading",
                           "policy": "Observed evaluation sequence: measure high, then test approved higher efforts only after a failed case",
                           "pins_changed": False}
    return decisions
