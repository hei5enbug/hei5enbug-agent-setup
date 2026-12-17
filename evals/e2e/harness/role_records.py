"""Import verified role measurements into public comparison records."""

from __future__ import annotations

import json
from pathlib import Path

from . import records, role_selection
from .pricing import CLAUDE_PRICES, CODEX_PRICES, claude_cost, codex_cost
from .usage import codex_requests

SYNTHETIC_MODEL = "<synthetic>"


def claude_transcript_cost(transcript: Path) -> float:
    """List cost of a Claude transcript: one usage per API message id, priced by that message's model."""
    usages = {}
    for line in transcript.read_text(encoding="utf-8").splitlines():
        event = json.loads(line) if line.strip() else {}
        message = event.get("message") or {}
        if event.get("type") == "assistant" and message.get("usage") and message.get("model"):
            usages[message.get("id") or event.get("uuid")] = (message["model"], message["usage"])
    total = 0.0
    for model, usage in usages.values():
        cache = usage.get("cache_creation") or {}
        one_hour = int(cache.get("ephemeral_1h_input_tokens", 0))
        cost = claude_cost(model, {
            "input": usage.get("input_tokens", 0), "output": usage.get("output_tokens", 0),
            "cache_read": usage.get("cache_read_input_tokens", 0), "cache_write_1h": one_hour,
            "cache_write_5m": cache.get("ephemeral_5m_input_tokens",
                                        max(int(usage.get("cache_creation_input_tokens", 0)) - one_hour, 0))})
        if cost is None:
            raise records.RecordError(f"no list price for {model} in {transcript.name}")
        total += cost
    if not usages:
        raise records.RecordError(f"no usage evidence in {transcript.name}")
    return round(total, 6)


def verified_claude_result(path: Path, result: dict) -> dict:
    """A Claude role run: the runner verified the model and effort, and the transcript holds only that model."""
    model, effort = result["model"], result["effort"]
    if (result.get("verified") is not True or result.get("host_model") != model
            or result.get("host_effort") != effort):
        raise records.RecordError(f"the runner did not verify the model and effort in {path.name}")
    transcript = Path((result.get("evidence") or {})["transcript"])
    models = {json.loads(line).get("message", {}).get("model") for line in
              transcript.read_text(encoding="utf-8").splitlines()
              if line.strip() and json.loads(line).get("type") == "assistant"} - {SYNTHETIC_MODEL}
    if models != {model}:
        raise records.RecordError(f"model evidence differs in {path.name}")
    if abs(claude_transcript_cost(transcript) - result["cost_usd"]) > 0.000002:
        raise records.RecordError(f"cost differs from transcript usage in {path.name}")
    return result


def verified_result(path: Path) -> dict:
    result = json.loads(path.read_text(encoding="utf-8"))
    model, effort = result["model"], result["effort"]
    if model in CLAUDE_PRICES and effort in records.EFFORTS:
        return verified_claude_result(path, result)
    if model not in CODEX_PRICES or effort not in records.EFFORTS:
        raise records.RecordError(f"unrecognized role measurement in {path.name}")
    rollout = Path(result["rollout"])
    events = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines() if line.strip()]
    turns = [event["payload"] for event in events if event.get("type") == "turn_context"]
    if not turns or any(turn.get("model") != model or turn.get("effort") != effort for turn in turns):
        raise records.RecordError(f"model or effort evidence differs in {path.name}")
    requests = codex_requests(events)
    if not requests or any(request["model"] != model for request in requests):
        raise records.RecordError(f"missing or mixed token evidence in {path.name}")
    cost = round(sum(codex_cost(model, request) for request in requests), 6)
    if abs(cost - result["cost_usd"]) > 0.000002:
        raise records.RecordError(f"cost differs from rollout usage in {path.name}")
    return result


def fixed_high_decisions(rows: list[dict], specs: dict) -> dict:
    fixed = {role: {**spec, "efforts": ["high"],
                    "model_efforts": {model: ["high"] for model in spec["models"]}}
             for role, spec in specs.items()}
    fields = ("status", "winner", "reason", "eligible", "dropped", "totals", "tie_group", "cases", "excluded_cases", "cost_unit", "pending_cases")
    results = {}
    for role, value in role_selection.select(rows, fixed).items():
        if value["status"] == "none":
            value.update(status="not decided", reason="No fully measured fixed-high candidate passes every required case repetition")
        results[role] = {key: value[key] for key in fields if key in value}
    return results


def record_results(root: Path, issue: int, revision: str, selected: list[str] | None = None) -> dict:
    rows = [verified_result(path) for path in sorted((root / "results").glob("*.json"))]
    rows = [row for row in rows if not selected or row["case"] in selected or f"{row['role']}:{row['case']}" in selected]
    if not rows:
        raise records.RecordError("no verified role results selected")
    cases, variants, runs = set(), {}, []
    for row in rows:
        case = f"{row['role']}:{row['case']}"
        variant = f"{row['model']}-{row['effort']}"
        cases.add(case)
        variants[variant] = revision
        grade = row.get("grade") or {}
        checks = {"accepted-result": row["passed"]}
        for problem in grade.get("found", []):
            checks[f"problem:{problem}"] = True
        for problem in grade.get("missed", []):
            checks[f"problem:{problem}"] = False
        if "outside" in grade:
            checks["no-outside-findings"] = not grade["outside"]
        models = {row["role"]: {"model": row["model"], "effort": row["effort"]}}
        if row.get("grader_model"):
            models["semantic grader"] = {"model": row["grader_model"], "effort": "high"}
        host = "claude" if row["model"] in CLAUDE_PRICES else "codex"
        runs.append({"case": case, "variant": variant, "host": host, "rep": row["rep"],
                     "models": models,
                     "checks": checks, "passed": row["passed"],
                     "wall_seconds": row.get("accepted_wall_seconds", row["wall_seconds"]) + row.get("earlier_wall_seconds", 0),
                     "cost_usd": round(row["cost_usd"] + row.get("grader_cost_usd", 0) + row.get("earlier_cost_usd", 0), 6)})
    metadata = root / "comparison.json"
    extra = json.loads(metadata.read_text(encoding="utf-8")) if metadata.is_file() else {}
    if extra.get("role_specs"):
        extra["decisions"] = role_selection.select(rows, extra["role_specs"])
        extra["fixed_high_decisions"] = fixed_high_decisions(rows, extra["role_specs"])
        extra["decision_scopes"] = {
            "fixed_high_decisions": "Complete fixed-high configurations; these choices determine the public verdicts.",
            "decisions": "Experimental case-specific high-first escalation results; these establish neither a fixed pin nor an adopted production route.",
        }
    verdicts = []
    for case in sorted(cases):
        role, identifier = case.split(":", 1)
        fixed = extra.get("fixed_high_decisions", {}).get(role)
        decision = fixed if fixed is not None else extra.get("decisions", {}).get(role, {})
        winner = decision.get("winner")
        retained = decision.get("cases", []) if fixed is not None else decision.get("candidates", {}).get(winner, {})
        if identifier in decision.get("excluded_cases", []) or (winner and identifier not in retained):
            verdict, reason = "not measured", "This case was excluded because it does not separate the candidates"
        elif decision.get("status") == "winner":
            verdict = "pass"
            if fixed is not None:
                reason = f"The fixed-high comparison selects {winner}; this case passes at high"
            else:
                effort = decision["candidates"][winner][identifier]["effort"]
                reason = f"The selected {winner} policy passes this case at {effort}"
        elif decision.get("status") == "none":
            verdict, reason = "fail", "No candidate passes the complete frozen role matrix"
        else:
            verdict = "not measured"
            reason = decision.get("reason", "No model choice is decided; consult the comparison metadata")
        verdicts.append({"case": case, "verdict": verdict, "step": reason})
    return records.build_record(issue, sorted(cases), variants, runs, verdicts, comparison={
        **extra,
        "kind": "role-model-choice" if any(row["model"] in CLAUDE_PRICES for row in rows) else "codex-model-choice",
        "models": sorted({row["model"] for row in rows}),
        "cost_coverage": "Candidate rollout requests and separately logged semantic grader usage; older unlogged graders excluded",
        "incomplete_earlier_usage": [{key: row[key] for key in ("role", "case", "model", "effort", "rep")}
                                     for row in rows if row.get("earlier_cost_complete") is False],
        "time_coverage": "Elapsed through accepted grading when captured; older rows contain candidate runner duration only",
    })
